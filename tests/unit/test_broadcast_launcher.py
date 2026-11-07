"""Offline launch gates: no service, model, Wine, game input or public stream I/O."""
import asyncio
import unittest
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, Mock, patch

from tools import broadcast


class BroadcastLauncherTests(unittest.TestCase):
    def controls(self, live=False):
        control = Mock()
        control._context.return_value = ({},)
        control._live.return_value = live
        return control

    def test_live_is_idempotent_without_voice_or_mutation(self):
        control, voice = self.controls(True), Mock()
        with patch.object(broadcast, 'api') as api:
            result = broadcast.go_live(control, voice)
        self.assertTrue(result['already_live'])
        self.assertEqual(result['start_calls'], 0)
        control.apply.assert_not_called()
        control.inspect.assert_not_called()
        voice.assert_not_called()
        api.assert_not_called()

    def test_failure_of_exact_button_proof_prevents_models(self):
        control, voice = self.controls(), Mock()
        control.inspect.side_effect = ValueError('unverified')
        with patch.object(broadcast, 'api') as api, self.assertRaises(ValueError):
            broadcast.go_live(control, voice)
        voice.assert_not_called()
        control.apply.assert_not_called()
        api.assert_not_called()

    def test_voice_failure_pauses_without_clicking_start(self):
        control = self.controls()
        with patch.object(broadcast, 'api', return_value={'mode': 'paused'}) as api:
            with self.assertRaises(broadcast.NotReady):
                broadcast.go_live(control, Mock(side_effect=broadcast.NotReady('no PCM')))
        control.apply.assert_not_called()
        self.assertEqual(api.call_args_list[-1].args, ('/runtime/control', {'action': 'pause'}))
        self.assertNotIn(('/game/control', {'action': 'resume'}), [call.args for call in api.call_args_list])

    def test_success_clicks_once_only_after_voices(self):
        control, order = self.controls(), []
        control.apply.side_effect = lambda action: order.append(action)
        def voice():
            order.append('voices')
            return [{'actor': 'main'}, {'actor': 'pet'}]
        with patch.object(broadcast, 'api', return_value={'mode': 'paused'}), \
                patch.object(broadcast, 'ready_for_start'), \
                patch.object(broadcast, 'wait_for', return_value=True):
            result = broadcast.go_live(control, voice)
        self.assertEqual(order, ['voices', 'start_live'])
        self.assertTrue(result['public_live'])
        control.apply.assert_called_once_with('start_live')

    def test_unknown_start_delivery_never_retries_or_pauses_live_ai(self):
        control = self.controls()
        control.apply.side_effect = ValueError('unknown delivery')
        with patch.object(broadcast, 'api', return_value={'mode': 'paused'}) as api, \
                patch.object(broadcast, 'ready_for_start'):
            with self.assertRaises(ValueError):
                broadcast.go_live(control, Mock(return_value=[]))
        control.apply.assert_called_once_with('start_live')
        self.assertNotIn(('/runtime/control', {'action': 'pause'}), [call.args for call in api.call_args_list])

    def test_game_or_bridge_failure_after_voices_prevents_public_start(self):
        control = self.controls()
        with patch.object(broadcast, 'api', return_value={'mode': 'paused'}) as api, \
                patch.object(broadcast, 'ready_for_start', side_effect=broadcast.NotReady('bridge stopped')):
            with self.assertRaises(broadcast.NotReady):
                broadcast.go_live(control, Mock(return_value=[{'actor': 'main'}, {'actor': 'pet'}]))
        control.apply.assert_not_called()
        self.assertEqual(api.call_args_list[-1].args, ('/runtime/control', {'action': 'pause'}))

    def test_running_session_is_not_paused_for_preflight(self):
        control, voice = self.controls(), Mock()
        with patch.object(broadcast, 'api', return_value={'mode': 'running'}) as api:
            with self.assertRaises(broadcast.NotReady):
                broadcast.go_live(control, voice)
        control.apply.assert_not_called()
        voice.assert_not_called()
        api.assert_called_once_with('/runtime/status')

    def test_missing_live_manifest_exits_before_any_service_action(self):
        with patch.object(broadcast, 'prepare') as prepare, self.assertRaises(SystemExit) as error:
            broadcast.main(['--go-live'])
        self.assertEqual(error.exception.code, 2)
        prepare.assert_not_called()

    def test_game_menu_or_old_save_cannot_pass_live_state_gate(self):
        from tools.companion_local import bridge
        from tools import stream_audio
        values = {'/runtime/status': {'ready': True, 'mode': 'paused'},
                  '/game/status': {'ready': True, 'degraded': False},
                  '/game/state': {'status': 'unavailable', 'source': 'live_process'}}
        with patch.object(broadcast, 'api', side_effect=lambda path: values[path]), \
                patch.object(stream_audio, 'status', return_value={
                    'physical_outputs_muted': True, 'virtual_sink_present': True}), \
                patch.object(bridge, 'run', return_value={'local_picture_output': True}):
            with self.assertRaisesRegex(broadcast.NotReady, '当前游戏状态'):
                asyncio.run(broadcast.preflight())

    def test_cold_start_reaches_prepare_before_resolving_absent_companion(self):
        control = self.controls()
        control._context.side_effect = AssertionError('absent companion must not be resolved')
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(broadcast, 'STATE', Path(directory)), \
                patch.object(broadcast, 'load_controls', return_value=control), \
                patch.object(broadcast, 'active', return_value=False), \
                patch.object(broadcast, 'prepare') as prepare, \
                patch.object(broadcast, 'preflight', new=AsyncMock(return_value={})), \
                patch.object(broadcast, 'go_live', return_value={'public_live': True}) as go_live:
            self.assertEqual(broadcast.main(['--go-live', '--controls-manifest', '/private/manifest']), 0)
        prepare.assert_called_once()
        go_live.assert_called_once()

    def test_existing_public_live_skips_all_preparation_at_main_entry(self):
        control = self.controls(True)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(broadcast, 'STATE', Path(directory)), \
                patch.object(broadcast, 'load_controls', return_value=control), \
                patch.object(broadcast, 'active', return_value=True), \
                patch.object(broadcast, 'prepare') as prepare, \
                patch.object(broadcast, 'preflight') as preflight, \
                patch.object(broadcast, 'go_live') as go_live:
            self.assertEqual(broadcast.main(['--go-live', '--controls-manifest', '/private/manifest']), 0)
        prepare.assert_not_called()
        preflight.assert_not_called()
        go_live.assert_not_called()

    def test_cancelled_voice_check_pauses_before_public_start(self):
        control = self.controls()
        with patch.object(broadcast, 'api', return_value={'mode': 'paused'}) as api:
            with self.assertRaises(KeyboardInterrupt):
                broadcast.go_live(control, Mock(side_effect=KeyboardInterrupt))
        control.apply.assert_not_called()
        self.assertEqual(api.call_args_list[-1].args, ('/runtime/control', {'action': 'pause'}))

    def test_preparation_preserves_already_running_programs(self):
        from tools.companion_local import bridge
        from tools import stream_audio
        from utils import probably_stolen_control
        def api(path, *args, **kwargs):
            return {'children': {'core': {'running': True}}, 'ready': True}
        with patch.object(broadcast, 'active', return_value=True), \
                patch.object(broadcast, 'api', side_effect=api) as api_call, \
                patch.object(broadcast, 'command') as command, \
                patch.object(stream_audio, 'enable'), \
                patch.object(probably_stolen_control, 'client_request', return_value={'ready': True}), \
                patch.object(bridge, 'run', new=AsyncMock(return_value={'local_picture_output': True})):
            broadcast.prepare()
        command.assert_not_called()
        self.assertTrue(all(len(call.args) == 1 for call in api_call.call_args_list))


if __name__ == '__main__':
    unittest.main()
