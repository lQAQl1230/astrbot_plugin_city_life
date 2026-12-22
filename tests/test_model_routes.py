import asyncio
import base64
import json
import threading
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import AsyncMock,Mock,patch
import test_web_reading as fixtures
from core.model_routes import Routes,endpoint,parsed,chat
from core.digital import device

class Models(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        p=Mock(provider_config={"api_base":"https://api.example.org/v1"})
        p.meta.return_value.id='main'
        p.get_model.return_value='cloud'
        self.provider=p
        self.ctx=Mock()
        self.ctx.get_provider_by_id.return_value=p
        self.ctx.get_using_provider.return_value=p
        self.ctx.llm_generate=AsyncMock(return_value=SimpleNamespace(completion_text='ok'))
        self.config={'video_review_provider_id':'custom-text','video_vision_provider_id':'custom-vl'}
        self.routes=Routes(self.ctx,self.config.get,asyncio.get_running_loop())

    async def test_leisure_provider(self):
        self.assertEqual(self.routes.identity("leisure"),self.routes.identity("city_script"))
        self.config["leisure_provider_id"]="independent"
        await self.routes.ask("leisure","choice")
        self.assertEqual(self.ctx.llm_generate.call_args.kwargs["chat_provider_id"],"independent")
        await self.routes.ask("city_script","script")
        self.assertEqual(self.ctx.llm_generate.call_args.kwargs["chat_provider_id"],"main")
        self.ctx.get_provider_by_id.side_effect=lambda k:self.provider if k=="main" else None
        self.assertFalse(self.routes.identity("leisure"))
        self.assertTrue(self.routes.identity("city_script"))

    async def test_provider(self):
        self.assertEqual(await self.routes.ask('city_script','script'),'ok')
        self.assertEqual(self.ctx.llm_generate.call_args.kwargs['chat_provider_id'],'main')
        self.assertFalse(self.routes.identity('web_read'))
        self.assertTrue(self.routes.identity('watch_chat'))
        self.assertEqual(await asyncio.to_thread(self.routes.reviewer(),'{}',lambda:False),'ok')
        self.assertEqual(self.ctx.llm_generate.call_args.kwargs['chat_provider_id'],'custom-text')
        self.config['watch_chat_route']='off'
        self.assertFalse(self.routes.identity('watch_chat'))

    async def test_vision(self):
        paths=[]
        async def check(**kw):
            paths.extend(kw['image_urls'])
            self.assertEqual(kw['chat_provider_id'],'custom-vl')
            self.assertEqual(Path(paths[0]).read_bytes(),b'img')
            return SimpleNamespace(completion_text='ok')
        self.ctx.llm_generate.side_effect=check
        fn=self.routes.vision(self.routes.identity('video_vision'))
        await asyncio.to_thread(fn,[base64.b64encode(b'img').decode()],'p',lambda:False,100)
        self.assertTrue(paths)
        self.assertFalse(Path(paths[0]).exists())

    async def test_custom(self):
        self.config.update(web_read_route='custom',cloud_text_base='https://api.example.org/v1',cloud_text_key='env:CITY_FAKE',cloud_text_model='sample')
        with patch.dict('os.environ',{'CITY_FAKE':'dummy'}),patch('core.model_routes.http.client.HTTPSConnection') as con:
            resp=con.return_value.getresponse.return_value
            resp.status=200
            resp.read.return_value=b'{"choices":[{"message":{"content":"hello"}}]}'
            self.assertEqual(await self.routes.ask('web_read','p'),'hello')
            self.assertEqual(con.return_value.request.call_args.args[1],'/v1/chat/completions')
            resp.status=302
            with self.assertRaises(RuntimeError):await self.routes.ask('web_read','p')
            self.ctx.llm_generate.assert_not_awaited()

    async def test_no_fallback(self):
        reader=self.routes.reviewer()
        self.provider.get_model.return_value='replacement'
        with self.assertRaises(RuntimeError):await asyncio.to_thread(reader,'{}',lambda:False)
        self.ctx.llm_generate.assert_not_awaited()
        for addr in ('http://example.com','https://localhost','https://127.0.0.1','https://user:x@example.com','https://example.com?token=a'):
            with self.assertRaises(ValueError):endpoint(addr)
        for text in ('{"evidence":1,"evidence":2}','{"evidence":true}'):
            with self.assertRaises(ValueError):parsed(text)

class Scope(unittest.TestCase):
    setUp=fixtures.Reading.setUp
    make=fixtures.Reading.make
    plan=fixtures.Reading.plan
    call=fixtures.Reading.call
    setup_read=fixtures.Reading.setup_read
    def test_reconfirm(self):
        self.setup_read()
        self.call('reflect_on')
        self.e.cloud_models=Mock()
        self.e.cloud_models.identity.return_value='new'
        self.assertFalse(self.call()['reflect'])
        with self.assertRaises(ValueError):self.call('reflect_on')
        self.assertTrue(device(self.e,'a',self.now,'reflect_on',topic='new')['reflect'])
        self.e.cloud_models.identity.return_value='other'
        self.assertFalse(self.call()['reflect'])
        self.e.video_pid='other'
        with self.assertRaises(ValueError):device(self.e,'a',self.now,'video_review',topic='BV1234567890')
        self.assertTrue(device(self.e,'a',self.now,'video_review',topic='BV1234567890',model_scope=['other',''])['video_queue'])


    def test_provider_ready_after_plugin_init(self):
        self.setup_read()
        self.e.cloud_models=Mock()
        self.e.cloud_models.identity.return_value=''
        self.assertFalse(self.call()['video_configured'])
        self.e.cloud_models.identity.return_value='ready'
        self.assertTrue(self.call()['video_configured'])
        self.assertEqual(self.call()['review_scope'],'ready')
        self.e.cloud_models.identity.return_value=''
        self.assertFalse(self.call()['video_configured'])
