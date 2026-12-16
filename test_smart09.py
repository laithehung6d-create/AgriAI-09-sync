"""Regression and acceptance checks for AgriAI 09; no live API keys required."""
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from pathlib import Path

from PIL import Image
from smart09 import (analyze_with_openai, build_summary, configure_survey, cost_comparison,
                     history_points, local_analysis, persist_summary, trend_analysis)
from trial_features import (BASE_MODEL, clear_photo_reference, run_detection_batch,
                            save_observation, save_photo_reference)
from trial_store import SQLiteStore, SupabaseStore

CLASSES='aphid,rệp,rep'

def picture(n):
    f=io.BytesIO()
    Image.new('RGB',(80,80),(n % 256,(n*7)%256,(n*13)%256)).save(f,'PNG')
    return f.getvalue()


def pred(n):
    return {'predictions':[{'class':'aphid','confidence':.9,'x':2+(i%15)*5,'y':2+(i//15)*5,'width':3,'height':3} for i in range(n)]}

class Smart09Tests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        self.root=Path(d.name); self.store=SQLiteStore(self.root)

    def visit(self, indices=(1,2,3,4,5), mode='leaf', protocol='P1', plant='C001', day=1):
        row=save_observation(self.store,name='Lô A',level=None,note='',count=None,batch_mode=mode,
            batch_payloads=[picture(i) for i in indices],survey_protocol=protocol,survey_plant=plant)
        row['stamp']=(datetime(2026,12,1,tzinfo=timezone.utc)+timedelta(days=day)).isoformat()
        self.store.write(row,replace=True)
        return row

    def analyze(self,row,counts,model=BASE_MODEL,threshold=25):
        ids=row['body']['photo_batch']['photo_ids']
        it=iter(counts)
        infer=Mock(side_effect=lambda images,*a: [pred(next(it)) for _ in images] if isinstance(images,list) else pred(next(it)))
        run_detection_batch(self.store,ids,model,threshold,infer,CLASSES)
        return persist_summary(self.store,row['id'],model,threshold,CLASSES),infer

    def test_five_leaf_acceptance_example_and_restart(self):
        row=self.visit(); s,infer=self.analyze(row,[5,15,30,0,50])
        self.assertEqual([r['count'] for r in s['rows']],[5,15,30,0,50])
        self.assertEqual(s['total'],100); self.assertEqual(s['density'],20)
        self.assertEqual(s['positive_pct'],80); self.assertEqual(s['max'],50)
        self.assertEqual(s['min'],0); self.assertEqual(s['median'],15)
        self.assertEqual(s['max_labels'],['C001 · L05']); self.assertTrue(s['eligible'])
        self.assertEqual(infer.call_count,2)
        self.assertEqual(SQLiteStore(self.root).get('observation',row['id'])['body']['survey09']['summary'],s)

    def test_missing_not_zero_partial_not_historical(self):
        row=self.visit(); ids=row['body']['photo_batch']['photo_ids']
        run_detection_batch(self.store,ids[:2],BASE_MODEL,25,lambda imgs,*a:[pred(0),pred(10)],CLASSES)
        s=persist_summary(self.store,row['id'],BASE_MODEL,25,CLASSES)
        self.assertEqual(s['pending_count'],3); self.assertEqual(s['valid_count'],2)
        self.assertEqual(s['density'],5); self.assertEqual(s['rows'][0]['count'],0)
        self.assertIsNone(s['rows'][2]['count']); self.assertFalse(s['eligible'])
        self.assertEqual(history_points(self.store.list('observation',scope=row['scope'])),[])

    def test_partial_failure_can_resume_without_recalling_completed_images(self):
        row=self.visit(); ids=row['body']['photo_batch']['photo_ids']
        broken=Mock(side_effect=[[pred(2),pred(3),pred(4)],RuntimeError('offline')])
        with self.assertRaises(RuntimeError):
            run_detection_batch(self.store,ids,BASE_MODEL,25,broken,CLASSES)
        partial=persist_summary(self.store,row['id'],BASE_MODEL,25,CLASSES)
        self.assertEqual(partial['valid_count'],3); self.assertFalse(partial['eligible'])
        resume=Mock(return_value=[pred(5),pred(6)])
        run_detection_batch(self.store,ids,BASE_MODEL,25,resume,CLASSES)
        summary=persist_summary(self.store,row['id'],BASE_MODEL,25,CLASSES)
        self.assertEqual(summary['total'],20); self.assertTrue(summary['eligible'])
        self.assertEqual(resume.call_count,1); self.assertEqual(len(resume.call_args.args[0]),2)

    def test_multi_leaf_photo_never_divided_by_files(self):
        row=self.visit(mode='plot'); s,_=self.analyze(row,[5,15,30,0,50])
        self.assertEqual(s['total'],100); self.assertIsNone(s['density']); self.assertIsNone(s['positive_pct'])
        self.assertFalse(s['eligible'])

    def test_correction_zero_and_exclusion_preserve_ai_and_recompute(self):
        row=self.visit(); s,_=self.analyze(row,[5,15,30,0,50]); ids=row['body']['photo_batch']['photo_ids']
        save_photo_reference(self.store,row,ids[0],0)
        s=persist_summary(self.store,row['id'],BASE_MODEL,25,CLASSES)
        self.assertEqual(s['rows'][0]['ai'],5); self.assertEqual(s['rows'][0]['manual'],0)
        self.assertEqual(s['total'],95); self.assertEqual(s['source'],'mixed')
        revised=configure_survey(self.store,row['id'],protocol='P1',plant='C001',excluded=[ids[4]])
        s=revised['body']['survey09']['summary']; self.assertEqual(s['total'],45); self.assertEqual(s['valid_count'],4)
        self.assertEqual(s['density'],11.25); self.assertEqual(s['rows'][4]['status'],'excluded')
        clear_photo_reference(self.store,row,ids[0]); s=persist_summary(self.store,row['id'],BASE_MODEL,25,CLASSES)
        self.assertEqual(s['total'],50); self.assertEqual(s['source'],'ai')

    def test_no_protocol_and_fixed_tree(self):
        row=self.visit(protocol=''); s,_=self.analyze(row,[5,15,30,0,50]); self.assertFalse(s['eligible'])
        changed=configure_survey(self.store,row['id'],protocol='P1',plant='C001')
        self.assertTrue(changed['body']['survey09']['summary']['eligible'])

    def test_trend_same_protocol_source_threshold_and_model(self):
        for day,n in enumerate([0,5,10,15],1):
            row=self.visit(indices=(20+day,),mode='leaf_plot',day=day)
            self.analyze(row,[n])
        other=self.visit(indices=(80,),mode='leaf_plot',protocol='OTHER',day=5); self.analyze(other,[90])
        changed=self.visit(indices=(81,),mode='leaf_plot',day=6); self.analyze(changed,[90],threshold=35)
        points=history_points(self.store.list('observation',scope=row['scope'],limit=100))
        sig=next(p['signature'] for p in points if p['protocol']=='P1' and p['signature'][6]==25)
        trend=trend_analysis(points,sig)
        self.assertEqual([p['density'] for p in trend['points']],[0,5,10,15])
        self.assertEqual(trend['per_day'],5); self.assertEqual(trend['forecast']['density'],20)
        self.assertEqual(trend['percent'],50)
        self.assertIsNone(trend_analysis(points)['forecast'])
        zero=trend_analysis([p for p in points if p['signature']==sig and p['density']<=5],sig)
        self.assertIsNone(zero['percent'])

    def test_reused_photo_not_new_sample(self):
        first=self.visit(indices=(6,),day=1); self.analyze(first,[10])
        second=self.visit(indices=(6,),day=2); self.analyze(second,[])
        t=trend_analysis(history_points(self.store.list('observation',scope=first['scope'])))
        self.assertEqual(len(t['points']),1); self.assertEqual(t['skipped'],1); self.assertNotIn('per_day',t)

    def test_batch_100_and_cache(self):
        row=self.visit(indices=tuple(range(100)),mode='leaf_plot'); s,infer=self.analyze(row,[1]*100)
        self.assertEqual(s['total'],100); self.assertEqual(s['density'],1); self.assertEqual(infer.call_count,34)
        offline=Mock(side_effect=AssertionError('Cached run must not call API'))
        run_detection_batch(self.store,row['body']['photo_batch']['photo_ids'],BASE_MODEL,25,offline,CLASSES)
        offline.assert_not_called()
        with self.assertRaisesRegex(ValueError,'100 ảnh'):
            self.visit(indices=tuple(range(101)))

    def test_quality_warnings_only_advisory(self):
        row=self.visit(indices=(1,2)); s,_=self.analyze(row,[0,10])
        self.assertTrue(s['rows'][0]['warnings']); self.assertEqual(s['valid_count'],2)
        self.assertEqual(s['excluded_count'],0)

    def test_openai_structured_analysis_and_no_photo_bytes(self):
        row=self.visit(indices=(12,)); self.analyze(row,[10])
        trend=trend_analysis(history_points(self.store.list('observation',scope=row['scope'])))
        result={'assessment':'Cần thêm mốc.','checks':['Kiểm tra lại.'],'limitations':['Chưa đủ mốc.']}
        client=Mock(); client.post.return_value.json.return_value={'output':[{'content':[{'type':'output_text','text':json.dumps(result)}]}]}
        self.assertEqual(analyze_with_openai(trend,'fake','model-test',client),result)
        payload=client.post.call_args.kwargs['json']; data=json.loads(payload['input'])
        self.assertFalse(payload['store']); self.assertEqual(data['series'][0]['density'],10)
        self.assertNotIn('photo_ids',payload['input'])
        client.post.return_value.json.return_value={'output':[{'content':[{'type':'output_text','text':'{}'}]}]}
        with self.assertRaises(ValueError): analyze_with_openai(trend,'fake','model-test',client)

    def test_cost_comparison_requires_equivalence(self):
        a=dict(area=100,material=60000,labor=40000,other=0)
        b=dict(area=200,material=80000,labor=60000,other=20000)
        self.assertEqual(cost_comparison(a,b)['b'],80000)
        self.assertIsNone(cost_comparison(a,b)['saving'])
        self.assertEqual(cost_comparison(a,b,True)['saving'],20)
        with self.assertRaises(ValueError): cost_comparison(a,{**b,'area':0})

    def test_supabase_bulk_lookup_contract(self):
        session=Mock(); session.request.return_value=SimpleNamespace(status_code=200,json=lambda:[])
        remote=SupabaseStore('https://trial.example.supabase.co','sb_secret_fake','agriai07-private',session)
        self.assertEqual(remote.get_many('run',[f'{i:064x}' for i in range(100)]),{})
        self.assertEqual(session.request.call_count,4)
        self.assertTrue(session.request.call_args.kwargs['params']['id'].startswith('in.('))

if __name__=='__main__': unittest.main()
