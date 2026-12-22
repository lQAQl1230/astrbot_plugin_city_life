import unittest, json
from unittest.mock import Mock
import test_digital
from core.digital import device
from core.leisure_ai import parse_choice

class Leisure(unittest.TestCase):
    def setUp(self):
        self.f=test_digital.Offline()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.e=self.f.e
        self.call=self.f.call
        self.e.leisure_ai_ids={'a'}
        self.e.cloud_models=Mock()
        self.e.cloud_models.identity.side_effect=lambda r:'active' if r=='leisure' else ''
        self.ask=self.e.cloud_models.sync
        self.ask.return_value='{"activity":"rest"}'
        self.e._fetch_emotion_mood_hint=Mock(return_value={'tendency_note':'轻快','hint':'PRIVATE'})
        self.e.memory.retrieve_memories=Mock(return_value={"mood":[{"summary":"PRIVATE 最近加班"}]})
        self.e.reader.launch=Mock()
        self.call('enable')
        self.call('online')

    def test_strict(self):
        for s in ('{}','{"activity":"video"}','{"activity":"rest","url":"x"}',
                  '{"activity":"game","activity":"rest"}','{"activity":"rest"}'*200):
            self.assertEqual(parse_choice(s,['rest']),'')
    def test_rest(self):
        self.assertFalse(self.call('tick')['active'])
        self.assertEqual(self.call()['leisure_choice'],'rest')
        self.call('tick',20)
        self.ask.assert_called_once()
        self.assertNotIn('PRIVATE',self.ask.call_args.args[1])
        self.assertIn('轻快',self.ask.call_args.args[1])
        self.assertIn('疲惫',self.ask.call_args.args[1])
        self.e.reader.launch.assert_not_called()
    def test_read(self):
        self.ask.return_value='{"activity":"read"}'
        self.assertEqual(self.call('tick')['attempts'],1)
        self.e.reader.launch.assert_called_once()
    def test_game(self):
        device(self.e,'a',self.f.now,'interests',topic='热爱游戏')
        self.ask.return_value='{"activity":"game"}'
        r=self.call('tick')
        self.assertIn('游戏',r['status'])
        self.e.reader.launch.assert_not_called()
    def test_invite(self):
        device(self.e,'a',self.f.now,'invite_mode',topic='auto')
        self.ask.return_value='{"activity":"invite"}'
        self.assertEqual(self.call('tick')['leisure_choice'],'invite')
        self.e.reader.launch.assert_not_called()
    def test_video(self):
        self.call('video_auto')
        self.ask.return_value='{"activity":"video"}'
        self.assertTrue(self.call('tick')['video_active'])
        self.e.reader.launch.assert_called_once()
    def test_denied(self):
        self.ask.return_value='{"activity":"video"}'
        self.assertFalse(self.call('tick')['video_active'])
    def test_revoked(self):
        def revoke(*a,**kw):
            self.call('offline')
            return '{"activity":"read"}'
        self.ask.side_effect=revoke
        with self.assertRaises(ValueError):self.call('tick')
        self.e.reader.launch.assert_not_called()
    def test_busy(self):
        self.f.plan(activity='上班')
        self.call('tick')
        self.ask.assert_not_called()
    def test_offline(self):
        self.call('offline')
        self.call('tick')
        self.ask.assert_not_called()
    def test_timeout(self):
        self.ask.side_effect=TimeoutError
        self.call('tick')
        self.assertEqual(self.call()['leisure_choice'],'')
        self.ask.assert_called_once()
    def test_limit(self):
        self.e.storage.set_setting('leisure_budget:v1:a',{'day':str(self.f.now.date()),'slots':['b','c']})
        self.call('tick')
        self.ask.assert_not_called()
    def test_manual(self):
        device(self.e,'a',self.f.now,'video_once',topic='BV1ouUWzPED9')
        self.call('tick')
        self.ask.assert_not_called()
    def test_disabled(self):
        self.e.leisure_ai_ids=set()
        self.call('tick')
        self.ask.assert_not_called()
    def test_coalesce(self):
        def nested(*a,**kw):
            self.assertIsNone(self.call('tick'))
            return '{"activity":"rest"}'
        self.ask.side_effect=nested
        self.call('tick')
        self.ask.assert_called_once()


    def test_slot_change(self):
        def change(*args,**kw):
            self.f.plan(activity='上班')
            return '{"activity":"read"}'
        self.ask.side_effect=change
        with self.assertRaises(ValueError):self.call('tick')
        self.e.reader.launch.assert_not_called()

    def test_forgive_late_video(self):
        self.call('video_auto')
        self.call('tick')
        self.assertTrue(self.call()['video_queue'])
        self.e.reader.launch.assert_not_called()

    def test_model_switch(self):
        def switch(*a,**kw):
            self.e.cloud_models.identity.side_effect=lambda r:'changed'
            return '{"activity":"read"}'
        self.ask.side_effect=switch
        with self.assertRaises(ValueError):self.call('tick')
        self.e.reader.launch.assert_not_called()

    def test_expired_peer_waits_for_heartbeat(self):
        from core.local_peers import _peer_view
        self.e.social_cid='b'
        view=_peer_view(self.e,'a')
        view.social_cid='a'
        view._digital_heartbeat=self.f.now.timestamp()-3600
        self.assertFalse(self.call()['leisure_peer_fresh'])
        device(view,'a',self.f.now,'tick')
        self.ask.assert_not_called()
        view._digital_heartbeat=self.f.now.timestamp()
        self.assertTrue(self.call()['leisure_peer_fresh'])
        self.assertTrue(self.call()['leisure_model_ready'])
        self.assertFalse(device(self.e,'b',self.f.now)['leisure_selected'])
        device(view,'a',self.f.now,'tick')
        self.ask.assert_called_once()
