"""Shared, read-only projections for garden views. No paid API calls.
The accepted survey configuration is the source of truth. References are scoped
by visit; an image reused in two visits does not inherit another visit's count.
"""
from __future__ import annotations
import io
import tempfile
import zipfile
from pathlib import Path
from smart09 import build_summary, get_many, history_points, local_analysis, trend_analysis
from trial_features import key_for, run_key
from trial_store import iterate_records, photo_key, save_photo, StorageError

DEFAULT_CLASSES = 'aphid,rệp,rep'


def is_visit(row):
    return row.get('kind') == 'observation' and row['body'].get('source') != 'visit-photo-reference' and bool(row['body'].get('plot_name'))


def visits(store, plot_id, limit=100):
    return [r for r in store.list('observation', scope=plot_id, limit=limit) if is_visit(r)]


def current_summary(store, row, model, threshold=25, classes=DEFAULT_CLASSES):
    if not row['body'].get('photo_batch'):
        return None
    cfg = (row['body'].get('survey09') or {}).get('analysis') or {}
    return build_summary(store, row, cfg.get('model',model), cfg.get('threshold',threshold), ','.join(cfg['classes']) if cfg.get('classes') else classes)


def live_history(store, records):
    """Recompute configured survey summaries in bulk, without any inference.
    Retain uncommitted v08 previews out of longitudinal history. Never write on read.
    """
    configured=[]
    for row in records:
        cfg=row['body'].get('survey09') or {}
        if is_visit(row) and row['body'].get('photo_batch') and cfg.get('analysis'):
            configured.append((row,cfg['analysis']))
    ids=[]; run_ids=[]; ref_ids=[]
    for row,a in configured:
        for i in row['body']['photo_batch']['photo_ids']:
            ids.append(i); run_ids.append(run_key(i,a['model'],a['threshold']))
            ref_ids.append(key_for('visit-photo-reference',row['id'],i))
    index = {'metas':get_many(store,'image',ids), 'runs':get_many(store,'run',run_ids),
             'refs':get_many(store,'observation',ref_ids)}
    updated={}
    for row,a in configured:
        body=dict(row['body']); cfg=dict(body['survey09'])
        cfg['summary']=build_summary(store,row,a['model'],a['threshold'],','.join(a['classes']),index=index)
        body['survey09']=cfg
        updated[row['id']]={**row,'body':body}
    return [updated.get(r['id'],r) for r in records if is_visit(r)]


def engine_for_plot(store, plot_id, limit=100):
    records=live_history(store,visits(store,plot_id,limit))
    points=history_points(records)
    trend=trend_analysis(points)
    return {'records':records,'points':points,'trend':trend,'facts':local_analysis(trend)}


def paid_analysis_enabled(settings):
    return (settings('AGRIAI_ENABLE_PAID_ANALYSIS') or '').strip().lower() in {'1','true','yes'} and bool(settings('OPENAI_API_KEY')) and bool(settings('OPENAI_MODEL'))


def garden_archive(store, research_zip, max_bytes=100*1024*1024):
    """Full garden archive + existing research backup, no mutation. Limit memory.
    Research ZIP is a separate archive intentionally; don't merge sample types.
    """
    from trial_commands import backup
    if len(research_zip)>max_bytes:
        raise ValueError('Gói nghiên cứu quá lớn; dùng lệnh sao lưu trong hướng dẫn.')
    # Estimate original size before downloading; final ZIP size is checked too.
    total=len(research_zip)
    for r in iterate_records(store,'image'):
        total += int(r['body'].get('size',0)) + 160000
        if total>max_bytes:
            raise ValueError('Kho ảnh vượt giới hạn tải ZIP trên web; dùng lệnh backup trong hướng dẫn.')
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp); target=base/'garden'; backup(store,target)
        out=base/'combined.zip'
        with zipfile.ZipFile(out,'w',compression=zipfile.ZIP_DEFLATED) as z:
            for p in sorted(target.rglob('*')):
                if p.is_file():
                    z.write(p,'garden/'+p.relative_to(target).as_posix())
            z.writestr('research.zip',research_zip)
            z.writestr('README.txt','garden/: restore bằng trial_commands.py restore; research.zip: khôi phục trong mục Dữ liệu & sao lưu. Hai kho không tự trộn số liệu.\n')
        if out.stat().st_size>max_bytes:
            raise ValueError('ZIP vượt giới hạn 100 MiB; dùng lệnh sao lưu.')
        return out.read_bytes()


class SharedUpload:
    """File-like adapter for a deliberate reuse of an existing garden original."""
    def __init__(self,store,photo_id):
        meta=store.get('image',photo_id)
        if not meta:
            raise ValueError('Ảnh không còn trong kho chung.')
        ext={'image/jpeg':'.jpg','image/png':'.png','image/webp':'.webp'}[meta['body']['mime']]
        self.name='shared_'+photo_id[:12]+ext
        self._store=store; self._id=photo_id
    def getvalue(self):
        import hashlib
        data=self._store.get_object(photo_key(self._id))
        if hashlib.sha256(data).hexdigest()!=self._id:
            raise StorageError('Ảnh gốc trong kho không khớp mã kiểm tra.')
        return data


def save_research_checkpoint(store, payload, *, limit=100*1024*1024, verified_chunks=()):
    """Immutable, explicit research recovery checkpoint in the shared private bucket.
    No SQL changes. Chunked objects are committed by a final hash-addressed manifest.
    The returned recovery code is required to restore; does not overwrite any data.
    """
    import hashlib,json
    if not payload or len(payload)>limit:
        raise ValueError('Gói nghiên cứu trống hoặc vượt 100 MiB; tải bản sao về máy thay thế.')
    code=hashlib.sha256(payload).hexdigest()
    chunks=[]
    for pos in range(0,len(payload),5*1024*1024):
        part=payload[pos:pos+5*1024*1024]
        digest=hashlib.sha256(part).hexdigest()
        if digest not in verified_chunks:
            store.put_object('research-backups/chunks/'+digest,part,'application/octet-stream')
        chunks.append({'sha256':digest,'size':len(part)})
    manifest={'format':'agriai09-research-checkpoint/1','size':len(payload),'sha256':code,'chunks':chunks}
    store.put_object('research-backups/manifests/'+code+'.json',json.dumps(manifest,sort_keys=True,separators=(',',':')).encode(),'application/json')
    return code


def fetch_research_checkpoint(store, code, *, limit=100*1024*1024):
    import hashlib,json,re
    code=str(code).strip().lower()
    if not re.fullmatch('[0-9a-f]{64}',code):
        raise ValueError('Mã khôi phục phải có 64 ký tự hex.')
    try:
        m=json.loads(store.get_object('research-backups/manifests/'+code+'.json'))
        if m['format']!='agriai09-research-checkpoint/1' or m['sha256']!=code or not 0<m['size']<=limit or not 1<=len(m['chunks'])<=20:
            raise ValueError('Manifest bản sao không hợp lệ.')
        out=io.BytesIO()
        for item in m['chunks']:
            d=item['sha256']; size=item['size']
            if not re.fullmatch('[0-9a-f]{64}',d) or not 0<size<=5*1024*1024 or out.tell()+size>limit:
                raise ValueError('Danh mục khối của bản sao không hợp lệ.')
            data=store.get_object('research-backups/chunks/'+d)
            if len(data)!=size or hashlib.sha256(data).hexdigest()!=d:
                raise ValueError('Khối sao lưu bị thiếu hoặc sai mã kiểm tra.')
            out.write(data)
        payload=out.getvalue()
        if len(payload)!=m['size'] or hashlib.sha256(payload).hexdigest()!=code:
            raise ValueError('Bản sao chưa hoàn chỉnh hoặc bị thay đổi.')
        return payload
    except (KeyError,TypeError,AttributeError) as exc:
        raise ValueError('Manifest bản sao không hợp lệ.') from exc


def single_run(store,row,model,classes=DEFAULT_CLASSES):
    from smart09 import class_filter
    i=row.get('photo_id')
    if not i or row['body'].get('photo_batch'): return None
    chosen=row['body'].get('single09')
    if chosen:
        run=store.get('run',chosen['run_id'])
        return run if run and run['photo_id']==i else None
    # Legacy single-image records have no accepted config; prefer the newest
    # compatible result for that image. Do not change history by viewing.
    return next((r for r in store.list('run',photo_id=i,limit=100) if r['body']['model']==model and r['body'].get('class_filter')==class_filter(classes)),None)


def accept_single(store,row,run):
    if row['body'].get('photo_batch') or not row.get('photo_id') or run['photo_id']!=row['photo_id']:
        raise ValueError('Kết quả AI không thuộc ghi nhận đơn ảnh.')
    latest=store.get('observation',row['id'])
    if not latest or latest['photo_id']!=run['photo_id']: raise ValueError('Không tìm thấy ghi nhận.')
    updated={**latest,'body':{**latest['body'],'single09':{'run_id':run['id']}}}
    store.write(updated,replace=True)
    return updated
