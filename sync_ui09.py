"""Garden pages use the exact same observation/run records and editing workflow."""
from __future__ import annotations
import streamlit as st
from smart_ui09 import survey_dashboard, trend_panel, thumbnail
from sync09 import current_summary, visits, DEFAULT_CLASSES, SharedUpload, single_run, accept_single
from trial_features import date_label, key_for, clean_name, run_key
from trial_store import StorageError
from trial_ui import garden_photo_batch, garden_details, photo_preview, safe_run, single_photo_manual_count, navigate, PAGE


def choose_plot(store, key):
    term=st.text_input('Tìm lô theo tên',key=key+'_search',max_chars=100).strip()
    if term:
        found=store.get('plot',key_for(clean_name(term,'tên lô').casefold()))
        plots=[found] if found else []
    else:
        plots=store.list('plot',limit=40)
        last=st.session_state.get('trial_last_plot')
        if last and not any(r['id']==last for r in plots):
            found=store.get('plot',last)
            if found: plots.insert(0,found)
    names={p['id']:p['body']['name'] for p in plots}
    if not names:
        st.info('Chưa tìm thấy lô. Tạo hoặc chọn lô ở Theo dõi vườn.')
        return None
    last=st.session_state.get('trial_last_plot')
    ids=list(names)
    chosen=st.selectbox('Lô khảo sát',ids,index=ids.index(last) if last in ids else 0,format_func=names.__getitem__,key=key+'_plot')
    st.session_state['trial_last_plot']=chosen
    return chosen


def choose_visit(store, plot, key, *, only_images=False):
    records=visits(store,plot)
    if only_images:
        records=[r for r in records if r['body'].get('photo_batch') or r['photo_id']]
    if not records:
        st.info('Chưa có lượt phù hợp trong lô này.')
        return None
    by_id={r['id']:r for r in records}
    last=st.session_state.get(f'last_visit09_{plot}')
    ids=list(by_id)
    selected=st.selectbox('Lượt khảo sát (tối đa 100 lượt gần nhất)',ids,index=ids.index(last) if last in ids else 0,format_func=lambda i:f"{date_label(by_id[i]['stamp'])} · {i[:8]} · {len((by_id[i]['body'].get('photo_batch') or {}).get('photo_ids',[])) or int(bool(by_id[i]['photo_id']))} ảnh",key=key+'_visit_'+plot)
    st.session_state[f'last_visit09_{plot}']=selected
    return by_id[selected]


def summary_view(store, row, model, settings, key):
    summary=current_summary(store,row,model,classes=settings('ROBOFLOW_APHID_CLASSES') or DEFAULT_CLASSES)
    if summary is None:
        garden_details(row)
        st.caption('Ghi nhận cũ/đơn ảnh không tự tính con/lá. Nếu có mẫu lá nhập tay, xem Engine trong lịch sử.')
        return
    if not (row['body'].get('survey09') or {}).get('analysis'):
        st.caption('Xem trước từ kết quả có sẵn. Vào Phân tích ảnh rệp để lưu cấu hình cho lịch sử.')
    ids=[r['photo_id'] for r in summary['rows']]
    pagekey=key+'_'+row['id']; offset=PAGE*st.session_state.get(pagekey,0)
    shown=navigate(pagekey,ids[offset:offset+PAGE+1])
    survey_dashboard(store,summary,row['id'],set(shown))


def single_photo(store,row,model,infer,settings,key,editable=False):
    i=row['photo_id']; classes=settings('ROBOFLOW_APHID_CLASSES') or DEFAULT_CLASSES
    run=single_run(store,row,model,classes)
    if editable:
        single_photo_manual_count(store, row, key)
        threshold=st.slider('Ngưỡng tin cậy AI (%)',1,99,run['body']['threshold'] if run else 25,key=key+'_th_'+row['id'])
        if st.button('Nhận diện ảnh đã lưu',key=key+'_run_'+row['id']):
            result=safe_run(store,i,model,threshold,infer,classes)
            if result:
                accept_single(store,row,result)
                st.rerun()
    manual = row['body'].get('manual_count')
    ai = run['body']['count'] if run else None
    accepted = manual if manual is not None else ai
    for column, (label, value) in zip(st.columns(3), (("Đếm tay", manual), ("AI", ai), ("Dùng", accepted))):
        column.metric(label, value if value is not None else "—")
    if run:
        with st.expander("Mô hình và ngưỡng của ảnh"):
            st.text(f"{run['body']['model']} · {run['body']['threshold']}%")
    st.caption("Đã nhận diện" if run else "Chưa có kết quả AI ở cấu hình này.")
    photo_preview(store,i,boxes=run['body']['boxes'] if run else None,key=key+'_'+row['id'],show_full=True)
    st.caption('Ghi nhận đơn ảnh không tự quy thành mật độ con/lá.')


def render_shared_page(store, page, model, infer, settings):
    key={'Tổng quan':'overview','Thư viện ảnh':'library','Phân tích ảnh rệp':'detect','Đánh giá mức độ rệp':'risk'}[page]
    if page!='Tổng quan': st.subheader(page+' · Vườn')
    st.caption('Dùng đúng hồ sơ đã lưu ở Theo dõi vườn; không sao chép lượt khảo sát, không gọi API khi chỉ xem.')
    plot=choose_plot(store,key)
    if not plot: return
    row=choose_visit(store,plot,key,only_images=page in {'Thư viện ảnh','Phân tích ảnh rệp'})
    if row:
        if page=='Phân tích ảnh rệp' and row['body'].get('photo_batch'):
            garden_photo_batch(store,row,model,infer,settings)
        elif row['body'].get('photo_batch'):
            summary_view(store,row,model,settings,key)
            if page=='Thư viện ảnh':
                ids=row['body']['photo_batch']['photo_ids']
                chosen=st.selectbox('Mở ảnh gốc / khung đã lưu',ids,format_func=lambda i:f'Ảnh {ids.index(i)+1:02d} · {i[:8]}',key=key+'_original_'+row['id'])
                summary=current_summary(store,row,model,classes=settings('ROBOFLOW_APHID_CLASSES') or DEFAULT_CLASSES)
                selected=next(r for r in summary['rows'] if r['photo_id']==chosen)
                run=store.get('run',selected['run_id']) if selected['run_id'] else None
                photo_preview(store,chosen,boxes=run['body']['boxes'] if run else None,key=key+'_full_'+row['id'],show_full=True)
        elif row['photo_id']:
            single_photo(store,row,model,infer,settings,key,editable=page=='Phân tích ảnh rệp')
        else:
            garden_details(row)
    if page in {'Tổng quan','Đánh giá mức độ rệp'}:
        trend_panel(store,plot,settings)


def research_reuse_picker(store):
    """Select immutable originals from a garden visit; no inference/no copying counts."""
    with st.expander('Dùng lại ảnh đã khảo sát vườn (không tải lại)',expanded=False):
        st.caption('Chỉ chọn nếu ảnh thực sự thuộc nhóm, lần lặp và mốc thí nghiệm sẽ khai báo. Số đếm tay của lượt vườn không tự chuyển sang thí nghiệm.')
        plot=choose_plot(store,'research_reuse')
        if not plot: return []
        row=choose_visit(store,plot,'research_reuse',only_images=True)
        if not row: return []
        ids=(row['body'].get('photo_batch') or {}).get('photo_ids') or [row['photo_id']]
        chosen=st.multiselect('Ảnh muốn liên kết vào hồ sơ thí nghiệm',ids,format_func=lambda i:f'Ảnh {ids.index(i)+1:02d} · {i[:8]}',key='reuse_'+row['id'])
        for i in chosen[:6]:
            try: st.image(thumbnail(store,i),width=84)
            except StorageError: st.caption('Không tải được ảnh thu nhỏ')
        if not chosen: return []
        ok=st.checkbox('Tôi xác nhận các ảnh thuộc cùng mẫu/lá sẽ khai báo ở biểu mẫu bên dưới',key='reuse_confirm_'+row['id'])
        return [SharedUpload(store,i) for i in chosen] if ok else []
