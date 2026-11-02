"""Send the existing OBS scene through a fixed local encoded relay to the companion."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.obs_local import OBS, LOCAL_ENCODED_PROFILE
from tools.companion_local import relay

PROFILE = LOCAL_ENCODED_PROFILE
_CANCEL_SETTLE_TIMEOUT = 15.0
_OBS_CLEANUP_TIMEOUT = 5.0


def _consume_task(task):
    if not task.cancelled():
        task.exception()


async def _settle_cancelled(task):
    """Keep cleanup alive through repeated caller cancellation, with bounded waiting.

    The independent transaction retains bridge_lock if the caller's wait expires.
    Relay operations have their own finite deadlines and retain process metadata
    until cleanup completes; a late completion is still owned, never abandoned.
    """
    deadline = asyncio.get_running_loop().time() + _CANCEL_SETTLE_TIMEOUT
    while not task.done():
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            task.add_done_callback(_consume_task)
            return
        try:
            await asyncio.wait({task}, timeout=remaining)
        except asyncio.CancelledError:
            continue
    _consume_task(task)


async def _stop_relay():
    task = asyncio.create_task(asyncio.to_thread(relay.run, 'stop'))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Cancelling to_thread does not stop its native thread. Retain the
        # transaction lock until the actual mutation finishes.
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        _consume_task(task)
        raise


def _summary(state, transport):
    return {'profile': PROFILE,
            'local_picture_output': state['local_encoded_output'] and transport['ready'],
            'local_encoded_output': state['local_encoded_output'],
            'relay_running': transport['running'],
            'public_stream_active': state['public_stream_active'],
            'physical_outputs_muted': state['physical_outputs_muted']}


async def _run_with_obs(action, obs):
    state = await obs.local_encoded_stream('status')
    transport = await asyncio.to_thread(relay.run, 'status')
    if action == 'status':
        return _summary(state, transport)
    if action == 'stop':
        try:
            state = await obs.local_encoded_stream('stop')
        finally:
            transport = await _stop_relay()
        return _summary(state, transport)
    if state['physical_outputs_muted'] is not True:
        raise RuntimeError('实体扬声器尚未静音，未启动本地输出。')
    if state['local_encoded_output']:
        if not transport['ready']:
            raise RuntimeError('本机编码输出已开启，但中继未就绪；请先停止本地输出。')
        return _summary(state, transport)
    requested_start = False
    start_task = asyncio.create_task(asyncio.to_thread(relay.run, 'start'))
    try:
        transport = await asyncio.shield(start_task)
        if not transport['ready']:
            raise RuntimeError('本机中继未就绪，未启动编码输出。')
        requested_start = True
        state = await obs.local_encoded_stream('start')
        transport = await asyncio.to_thread(relay.run, 'status')
        if not transport['ready']:
            raise RuntimeError('本机中继在编码输出启动后退出。')
        return _summary(state, transport)
    except BaseException:
        # First settle the real thread; only its lock-protected creation receipt
        # can authorize cleanup. A prior status snapshot is not ownership.
        receipt = None
        try:
            receipt = await asyncio.shield(start_task)
        except Exception:
            pass  # relay.start already cleans its own failed creation.
        if requested_start:
            try:
                await asyncio.wait_for(obs.local_encoded_stream('stop'), _OBS_CLEANUP_TIMEOUT)
            except Exception:
                pass
        if receipt is not None and receipt.get('created_here') is True:
            try:
                await asyncio.to_thread(relay.stop_created, receipt)
            except Exception:
                pass  # Preserve the initiating error; relay retains owned metadata.
        raise


async def _owned_run(action, obs):
    # OBS has no atomic target-check-and-start RPC. Keep one operator and reject
    # concurrent bridge commands, including those from separate CLI processes.
    with relay.bridge_lock():
        if obs is not None:
            return await _run_with_obs(action, obs)
        async with OBS() as connection:
            return await _run_with_obs(action, connection)


async def run(action, *, obs=None):
    if action not in ('status', 'start', 'stop'):
        raise ValueError('Unsupported local bridge action')
    transaction = asyncio.create_task(_owned_run(action, obs))
    try:
        return await asyncio.shield(transaction)
    except asyncio.CancelledError:
        # Cancel once. Repeated cancellation of this caller must not repeatedly
        # interrupt the transaction's creation receipt and cleanup sequence.
        transaction.cancel()
        await _settle_cancelled(transaction)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status', 'start', 'stop'], default='status', nargs='?')
    args = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(run(args.action)), ensure_ascii=False))
    except (OSError, RuntimeError, asyncio.TimeoutError) as error:
        parser.exit(1, str(error) + '\n')
