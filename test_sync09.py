"""Cross-view regression tests without real keys or Streamlit."""
import io,json,tempfile,unittest,zipfile,hashlib
from unittest.mock import Mock
from pathlib import Path
from test_smart09 import picture,pred,CLASSES
from smart09 import persist_summary,history_points
from sync09 import current_summary,live_history,engine_for_plot,paid_analysis_enabled,garden_archive,SharedUpload,save_research_checkpoint,fetch_research_checkpoint,single_run,accept_single
from trial_store import SQLiteStore,save_photo,photo_key
from trial_features import BASE_MODEL,run_detection_batch,save_observation,save_photo_reference,clear_photo_reference

class Sync09Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.store=SQLiteStore(self.tmp.name)
    def make(self,ids=(1,2,3,4,5),mode='leaf_plot',protocol='P1'):
        return save_observation(self.store,name='Test',level=None,note='',count=None,batch_mode=mode,batch_payloads=[picture(i) for i in ids],survey_protocol=protocol,survey_plant='C1')
    def detect(self,row,counts):
        data=iter(counts)
        infer=Mock(side_effect=lambda imgs,*a:[pred(next(data)) for _ in imgs] if isinstance(imgs,list) else pred(next(data)))
        run_detection_batch(self.store,row['body']['photo_batch']['photo_ids'],BASE_MODEL,25,infer,CLASSES)
        persist_summary(self.store,row['id'],BASE_MODEL,25,CLASSES)
        return infer
    def test_live_engine_after_reference_edit_without_snapshot_write(self):
        row=self.make(); self.detect(row,[5,15,30,0,50]); photo=row['body']['photo_batch']['photo_ids'][2]
        old=self.store.get('observation',row['id'])
        save_photo_reference(self.store,row,photo,20) # simulate interruption before snapshot write
        fresh=current_summary(self.store,old,BASE_MODEL)
        self.assertEqual((fresh['total'],fresh['density'],fresh['positive_pct']),(90,18,80))
        after=engine_for_plot(self.store,row['scope'])
        self.assertEqual(after['trend']['latest']['density'],18)
        self.assertEqual(after['records'][0]['body']['survey09']['summary'],fresh)
        self.assertIn('18.00',after['facts'][0]); self.assertEqual(old['body']['survey09']['summary']['total'],100)
        clear_photo_reference(self.store,row,photo)
        self.assertEqual(engine_for_plot(self.store,row['scope'])['trend']['latest']['density'],20)
    def test_views_use_accepted_config_not_slider_default(self):
        row=self.make(ids=(1,)); self.detect(row,[4]); row=self.store.get('observation',row['id'])
        run_detection_batch(self.store,row['body']['photo_batch']['photo_ids'],BASE_MODEL,35,None,CLASSES)
        persist_summary(self.store,row['id'],BASE_MODEL,35,CLASSES)
        self.assertEqual(current_summary(self.store,self.store.get('observation',row['id']),BASE_MODEL,25)['threshold'],35)
    def test_references_are_scoped_to_visit(self):
        first=self.make(ids=(1,)); second=self.make(ids=(1,)); self.detect(first,[5]); persist_summary(self.store,second['id'],BASE_MODEL,25,CLASSES)
        i=first['body']['photo_batch']['photo_ids'][0]; save_photo_reference(self.store,first,i,0)
        rows=live_history(self.store,[self.store.get('observation',first['id']),self.store.get('observation',second['id'])])
        self.assertEqual([x['body']['survey09']['summary']['total'] for x in rows],[0,5])
    def test_legacy_preview_not_history_until_config_saved(self):
        row=self.make(ids=(3,)); run_detection_batch(self.store,row['body']['photo_batch']['photo_ids'],BASE_MODEL,25,lambda *a:pred(7),CLASSES)
        self.assertEqual(current_summary(self.store,row,BASE_MODEL)['total'],7)
        self.assertFalse(engine_for_plot(self.store,row['scope'])['points'])
        persist_summary(self.store,row['id'],BASE_MODEL,25,CLASSES)
        self.assertEqual(engine_for_plot(self.store,row['scope'])['trend']['latest']['density'],7)
    def test_paid_default_off_even_with_old_key(self):
        env={'OPENAI_API_KEY':'fake','OPENAI_MODEL':'test'}
        self.assertFalse(paid_analysis_enabled(env.get)); env['AGRIAI_ENABLE_PAID_ANALYSIS']='false'; self.assertFalse(paid_analysis_enabled(env.get))
        env['AGRIAI_ENABLE_PAID_ANALYSIS']='true'; self.assertTrue(paid_analysis_enabled(env.get)); del env['OPENAI_MODEL']; self.assertFalse(paid_analysis_enabled(env.get))
    def test_research_reuses_exact_bytes_and_run_no_duplicate(self):
        row=self.make(ids=(6,)); self.detect(row,[9]); i=row['body']['photo_batch']['photo_ids'][0]
        file=SharedUpload(self.store,i); self.assertEqual(hashlib.sha256(file.getvalue()).hexdigest(),i)
        self.assertEqual(save_photo(self.store,file.getvalue())['id'],i)
        never=Mock(side_effect=AssertionError('No extra API call'))
        self.assertEqual(run_detection_batch(self.store,[i],BASE_MODEL,25,never,CLASSES)[0]['body']['count'],9)
        never.assert_not_called(); self.assertEqual(len(self.store.list('image')),1)
    def test_combined_backup_has_both_kinds(self):
        row=self.make(ids=(1,)); self.detect(row,[2]); original=row['body']['photo_batch']['photo_ids'][0]
        research=b'research fixture'; archive=garden_archive(self.store,research)
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            self.assertEqual(z.read('research.zip'),research)
            self.assertEqual(z.read('garden/originals/'+original),picture(1)); self.assertIn('garden/manifest.json',z.namelist())
        with self.assertRaises(ValueError): garden_archive(self.store,research,max_bytes=1)
    def test_single_view_accepted_config_is_shared(self):
        row=save_observation(self.store,name='Test',level=None,note='',count=None,payload=picture(8))
        run=run_detection_batch(self.store,[row['photo_id']],BASE_MODEL,25,lambda *a:pred(3),CLASSES)[0]
        accept_single(self.store,row,run)
        run_detection_batch(self.store,[row['photo_id']],BASE_MODEL,35,None,CLASSES)
        self.assertEqual(single_run(self.store,self.store.get('observation',row['id']),BASE_MODEL)['id'],run['id'])
    def test_checkpoint_integrity_reopen(self):
        payload=b'example research zip'; code=save_research_checkpoint(self.store,payload)
        self.assertEqual(fetch_research_checkpoint(SQLiteStore(self.tmp.name),code),payload)
        self.assertEqual(save_research_checkpoint(self.store,payload),code)
        with self.assertRaises(ValueError): fetch_research_checkpoint(self.store,'../invalid')
        (Path(self.tmp.name)/'research-backups'/'chunks'/hashlib.sha256(payload).hexdigest()).write_bytes(b'bad')
        with self.assertRaises(ValueError): fetch_research_checkpoint(self.store,code)

if __name__=='__main__': unittest.main()
