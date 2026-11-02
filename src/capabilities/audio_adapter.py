# SPDX-License-Identifier: GPL-3.0-only
"""Bind existing media methods without importing or constructing an audio engine.

The trusted builder(actor, text) selects the local configured voice and applies
the existing broadcast policy. It must never be built from a caller-supplied
provider dictionary. The executor adds its own actor and local epoch markers.
"""
from .executor import CapabilityExecutor, CapabilityRejected


class AudioRuntimeHooks:
    """Only media cleanup; no Python input queue, model, timer or game agent."""
    def __init__(self, audio):
        self._audio = audio

    def _runtime_clear_inputs(self):
        # Rust owns input admission. There is no Python chat input queue here.
        pass

    def _runtime_clear_chat(self):
        self._audio.clear_chat_queues()

    def _runtime_estop(self):
        self._audio.emergency_stop()


def create_audio_executor(runtime, audio, build_speech):
    """Opt-in factory for fresh injected objects; does not instantiate either one.

`audio` implements the established Audio methods audio_synthesis,
bind_runtime_control, clear_chat_queues and emergency_stop. `runtime` is a fresh
RuntimeControl with no handler. Existing production bindings are never replaced.
"""
    if getattr(runtime, 'handle', None) is not None:
        raise CapabilityRejected('runtime_already_bound')
    if getattr(audio, 'runtime_control', None) is not None:
        raise CapabilityRejected('audio_already_bound')
    required = ('audio_synthesis', 'bind_runtime_control', 'clear_chat_queues', 'emergency_stop')
    if not callable(build_speech) or not all(callable(getattr(audio, name, None)) for name in required):
        raise CapabilityRejected('invalid_media_adapter')

    def enqueue(request):
        built = build_speech(request.actor, request.text)
        allowed = {'type', 'tts_type', 'data', 'config', 'username', 'content', 'speaker',
                   'runtime_epoch', 'runtime_playback_epoch', 'runtime_sound_epoch'}
        if type(built) is not dict or built.keys() - allowed:
            raise CapabilityRejected('invalid_speech_message')
        message = dict(built)
        message.update(type='reread', speaker=request.actor, content=request.text, **request.markers())
        def submit():
            receipt = audio.audio_synthesis(message)
            if receipt is False or (isinstance(receipt, dict) and 'code' in receipt and receipt['code'] != 200):
                raise CapabilityRejected('media_rejected')
            # Legacy None acknowledges only dispatch, never synthesis or playback.
        request.publish(submit)

    hooks = AudioRuntimeHooks(audio)
    runtime.handle = hooks
    try:
        audio.bind_runtime_control(runtime)
    except Exception:
        runtime.handle = None
        raise CapabilityRejected('media_binding_failed') from None
    return CapabilityExecutor(runtime, enqueue)
