import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from tools.companion_events.prepare_patch import prepare

class PrepareTest(unittest.TestCase):
    def test_prepare_keeps_active_app_bytes_unchanged_and_records_private_backups(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);app=root/'app';(app/'resource/js').mkdir(parents=True)
            sources={'main.js':b'global.__mediasdk_ipc__=ee.instance.ipc,;ee.instance.ipc.handle("MEDIASDK_CALL_FROM_RENDERER_ASYNC",(async(e,t,r)=>{var n,i;try{let e;', 'resource/js/42303.3878a87e.js':b'c.cursor&&(this.cursorRef=c.cursor),this.internalExtRef=c.internalExt;for(const e of R)M=e.now,I=I.concat(e.messages);'}
            for rel,data in sources.items():(app/rel).write_bytes(data)
            expected={rel:hashlib.sha256(data).hexdigest() for rel,data in sources.items()}
            owner=root/'private/owner.json';output=root/'review'
            with patch('tools.companion_events.prepare_patch.EXPECTED',expected):plan=prepare(app,output,owner,root/'pipe_client.exe',root/'runtime.json')
            secret=json.loads(owner.read_text())['token'];self.assertNotIn(secret,(output/'plan.json').read_text());self.assertTrue(plan['prepared_only'])
            for rel,data in sources.items():
                self.assertEqual((app/rel).read_bytes(),data);self.assertEqual((output/'backup'/rel).read_bytes(),data);self.assertEqual((output/'backup'/rel).stat().st_mode&0o777,0o600)
            self.assertEqual(owner.stat().st_mode&0o777,0o600);self.assertEqual(owner.parent.stat().st_mode&0o777,0o700)
            candidate=(output/'staged/main.js').read_text();self.assertLess(candidate.index('DFY_PUBLIC_EVENTS_POLL'),candidate.index('var n,i;try{let e;'))
            encoded_owner=candidate.split('ownerFile:',1)[1]
            decoded_owner=json.JSONDecoder().raw_decode(encoded_owner)[0]
            self.assertEqual(decoded_owner,'Z:'+str(owner.resolve()).replace('/',chr(92)))
            self.assertNotIn(chr(92)*2,decoded_owner)
    def test_version_mismatch_refuses_before_creating_owner_or_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);app=root/'app';app.mkdir();(app/'main.js').write_text('wrong version')
            with self.assertRaisesRegex(ValueError,'app_hash_mismatch'):prepare(app,root/'review',root/'private/owner.json',root/'pipe_client.exe',root/'runtime.json')
            self.assertFalse((root/'review').exists());self.assertFalse((root/'private').exists())

if __name__=='__main__':unittest.main()
