"""Streamlit dashboard for the AgriAI 09 survey workflow."""
from __future__ import annotations

import hashlib
import html
import json

import pandas as pd
import requests
import streamlit as st

from smart09 import (analyze_with_openai, cost_comparison, get_summary, history_points, local_analysis, trend_analysis)
from trial_features import date_label
from trial_store import StorageError, photo_key
from sync09 import live_history, paid_analysis_enabled


def color_for(count):
    if count is None:
        return '#87978e'
    return '#c54d48' if count >= 30 else '#d49b29' if count >= 10 else '#2d9562'


def thumbnail(store, photo_id):
    # Content-addressed immutable thumbnail, cache per session only.
    key = '_09_thumb_cache'
    cache = st.session_state.setdefault(key, {})
    if photo_id not in cache:
        if len(cache) >= 60:
            cache.pop(next(iter(cache)))
        cache[photo_id] = store.get_object(photo_key(photo_id, True))
    return cache[photo_id]


def survey_dashboard(store, summary, visit_id, visible_ids=None):
    if not summary:
        st.info('Chưa có kết quả phân tích cho lượt này.')
        return
    leaf = summary['mode'] in {'leaf','leaf_plot'}
    total, density = summary['total'], summary['density']
    with st.container(border=True):
        st.markdown('#### 🌿 Kết quả khảo sát từng '+('lá' if leaf else 'ảnh'))
        st.caption(f"{summary['model']} · ngưỡng AI {summary['threshold']}% · {summary['ai_completed']}/{summary['photo_count']-summary['excluded_count']} ảnh có kết quả AI · {summary['manual_count']} ảnh có số đếm tay")
        a,b=st.columns(2)
        a.metric('Tổng rệp quan sát' if leaf else 'Tổng vị trí đếm qua ảnh', f'{total:,} con' if total is not None else '—')
        b.metric('Mật độ trung bình' if leaf else 'Ảnh có số đếm', f'{density:.2f} con/lá' if density is not None else ('—' if leaf else f"{summary['valid_count']}/{summary['photo_count']}"))
        if leaf:
            c,d=st.columns(2)
            c.metric('Lá nhiều rệp nhất', f"{summary['max']} con" if summary['max'] is not None else '—')
            d.metric('Tỷ lệ lá có rệp', f"{summary['positive_pct']:.1f}%" if summary['positive_pct'] is not None else '—')
            if summary['max_labels']:
                st.caption('Lá có số đếm cao nhất: '+', '.join(summary['max_labels'][:6]))
            if density is not None:
                st.caption(f"Thấp nhất {summary['min']} · trung vị {summary['median']:g} · {summary['valid_count']} lá có số đếm")
        if summary['pending_count'] or summary['excluded_count']:
            st.warning(f"{summary['pending_count']} ảnh chưa có số đếm · {summary['excluded_count']} ảnh đã loại. Chỉ tính trên các ảnh hợp lệ có số đếm; không coi ảnh thiếu là 0.")
        if not leaf:
            st.caption('Ảnh theo lô/cây có thể chứa nhiều lá hoặc chụp trùng vùng; tổng chỉ là cộng số vị trí qua các ảnh, không tự tính con/lá.')
        if leaf and not summary['eligible']:
            st.caption('Để ghi vào chuỗi mật độ, cần mã quy trình, số đếm đầy đủ trên các ảnh giữ lại; chế độ một cây cần mã cây cố định.')
        if leaf:
            st.caption('Màu minh họa: xanh dưới 10, vàng 10–29, đỏ từ 30 con/lá. Chưa phải ngưỡng phun đã kiểm chứng.')
        maximum=max(30,summary['max'] or 0)
        for r in summary['rows']:
            if visible_ids is not None and r['photo_id'] not in visible_ids:
                continue
            left,right = st.columns([1,4], vertical_alignment='center')
            try:
                left.image(thumbnail(store,r['photo_id']),width=104)
            except StorageError:
                left.caption('Ảnh không tải được')
            status={'ai':'AI','manual':'Đếm tay ưu tiên','pending':'Chưa có kết quả','excluded':'Đã loại'}[r['status']]
            count=r['count']
            label=html.escape(r['label'])
            value=f'{count} con' if count is not None else '—'
            color=color_for(count) if leaf else '#428464'
            width=100*count/maximum if count is not None else 0
            right.markdown(f'''<div style="padding:.3rem 0 .55rem;">
            <div style="display:flex;justify-content:space-between;gap:.5rem;font-weight:650;"><span>{label}</span><span style="color:{color}">{value}</span></div>
            <div style="height:10px;background:#dbe6df;border-radius:10px;margin:.45rem 0;overflow:hidden"><div style="width:{width:.2f}%;height:100%;background:{color};border-radius:10px;"></div></div></div>''',unsafe_allow_html=True)
            right.caption(status+ (f" · AI {r['ai']} con" if r['manual'] is not None and r['ai'] is not None else ''))
            if r['warnings']:
                right.caption('⚠ '+'; '.join(r['warnings']))
        st.caption('Ảnh thu nhỏ lấy từ ảnh gốc đã lưu. Chọn ảnh ở mục kiểm tra bên dưới để mở ảnh và khung AI.')
        csv=pd.DataFrame([{ 'Mã':r['label'],'Ảnh':r['photo_id'],'AI':r['ai'],'Đếm tay':r['manual'],'Dùng':r['count'],'Trạng thái':r['status'],'Cảnh báo':'; '.join(r['warnings'])} for r in summary['rows']])
        st.download_button('Tải bảng số đếm từng ảnh (.csv)',csv.to_csv(index=False).encode('utf-8-sig'),f'agriai09_{visit_id[:8]}.csv','text/csv',key=f'csv09_{visit_id}',on_click='ignore')


def trend_panel(store, plot_id, settings):
    records=live_history(store,store.list('observation',scope=plot_id,limit=100))
    points=history_points(records)
    st.markdown('#### 📈 AgriAI Engine · Diễn biến mật độ')
    st.caption('Bộ phân tích thuật toán nội bộ, không cần API ngôn ngữ.')
    if not points:
        st.info('Chưa có lượt định lượng hoàn chỉnh có mã quy trình. Khảo sát ảnh từng lá hoặc ghi mẫu thủ công để bắt đầu.')
        return
    signatures=list(dict.fromkeys(p['signature'] for p in points))
    def label(signature):
        p=next(p for p in points if p['signature']==signature)
        source={'manual-sample':'Mẫu đếm tay tổng hợp','manual':'Đếm tay từng ảnh','ai':'AI','mixed':'AI + đếm tay'}[p['source']]
        detail = (' · '+str(signature[5])+' · '+str(signature[6])+'% · '+','.join(signature[7]) if len(signature)>7 else '')
        plant = (' · '+str(signature[3]) if len(signature)>3 and signature[3] else '')
        mode = (' · '+{'leaf':'Một cây','leaf_plot':'Theo lô'}.get(signature[1],signature[1]) if len(signature)>3 else '')
        return f"{p['protocol']} · {source}{mode}{plant}{detail}"
    signature=st.selectbox('Chuỗi dữ liệu có thể so sánh',signatures,format_func=label,key=f'trend09_{plot_id}')
    trend=trend_analysis(points,signature)
    latest=trend['latest']
    a,b=st.columns(2)
    a.metric('Mật độ mới nhất',f"{latest['density']:.2f} con/lá")
    b.metric('Biến động mỗi ngày',f"{trend['per_day']:+.2f} con/lá/ngày" if 'per_day' in trend else 'Chưa đủ mốc')
    df=pd.DataFrame([{'Thời điểm':pd.to_datetime(p['stamp'],utc=True).tz_convert('Asia/Ho_Chi_Minh'),'Con/lá':p['density'],'Số lá':p['leaves'],'Số rệp':p['total']} for p in trend['points']])
    st.line_chart(df,x='Thời điểm',y='Con/lá')
    st.caption('Tối đa 100 lượt gần nhất; thời điểm dùng lúc lưu ghi nhận. Chuỗi chỉ ghép cùng lô, quy trình, nguồn đếm và cấu hình AI. Không phải tốc độ sinh sản của rệp.')
    with st.expander('Bảng dữ liệu lịch sử'):
        st.dataframe(df,hide_index=True)
        st.download_button('Tải lịch sử mật độ',df.to_csv(index=False).encode('utf-8-sig'),'agriai09_mat_do.csv','text/csv',key=f'trend_csv09_{plot_id}',on_click='ignore')
    for fact in local_analysis(trend):
        st.text(fact)
    api_key=settings('OPENAI_API_KEY')
    if not paid_analysis_enabled(settings):
        st.caption('Engine thuật toán đang hoạt động. API trả phí tắt mặc định.')
        return
    st.caption('Chỉ gửi số liệu tổng hợp, mốc thời gian, mã quy trình và nhận định đã tính. Không gửi ảnh hoặc ghi chú tự do.')
    fingerprint=hashlib.sha256(json.dumps({'trend':trend,'model':settings('OPENAI_MODEL')},ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    cache=f'analysis09_{plot_id}'
    saved=st.session_state.get(cache)
    if st.button('Phân tích bổ sung bằng OpenAI (có phí)',key=f'openai09_{plot_id}',disabled=bool(saved and saved[0]==fingerprint)):
        try:
            with st.spinner('AI đang diễn giải chuỗi số liệu...'):
                answer=analyze_with_openai(trend,api_key,settings('OPENAI_MODEL'))
            st.session_state[cache]=(fingerprint,answer)
        except (requests.RequestException,ValueError,KeyError,TypeError):
            st.warning('Không lấy được phân tích OpenAI. Kiểm tra API key, quyền mô hình và hạn mức. Phân tích bằng công thức vẫn sử dụng được.')
    saved=st.session_state.get(cache)
    if saved and saved[0]==fingerprint:
        answer=saved[1]
        with st.container(border=True):
            st.markdown('**Nhận định AI (tham khảo)**')
            st.text(answer['assessment'])
            st.markdown('**Việc nên kiểm tra**')
            for text in answer['checks']:
                st.text('• '+text)
            st.markdown('**Giới hạn và dữ liệu còn thiếu**')
            for text in answer['limitations']:
                st.text('• '+text)
            st.caption('AI không thay đổi dữ liệu gốc; đối chiếu nhận định với bảng số liệu trước khi sử dụng.')
    elif saved:
        st.caption('Dữ liệu đã thay đổi. Chạy phân tích lại để cập nhật nhận định.')


def cost_panel():
    with st.expander('So sánh chi phí xử lý trên 100 m²',expanded=False):
        st.caption('Nhập tổng chi phí thực tế của cả đợt, gồm tất cả lần xử lý. Hai phương án cần cùng cây trồng, khoảng thời gian và điều kiện so sánh.')
        cols=st.columns(2)
        items=[]
        for index,col in enumerate(cols):
            with col:
                st.markdown('**Phương án '+('A (đối chiếu)' if index==0 else 'B (thử nghiệm)')+'**')
                area=st.number_input('Diện tích (m²)',min_value=0.1,value=100.0,step=10.0,key=f'cost09_area{index}')
                material=st.number_input('Chế phẩm, nguyên liệu và hao hụt (đ)',min_value=0,step=1000,key=f'cost09_material{index}')
                labor=st.number_input('Công pha, phun và kiểm tra (đ)',min_value=0,step=1000,key=f'cost09_labor{index}')
                other=st.number_input('Thiết bị, ứng dụng và chi phí khác (đ)',min_value=0,step=1000,key=f'cost09_other{index}')
                items.append(dict(area=area,material=material,labor=labor,other=other))
        checked=st.checkbox('Đã kiểm chứng hai phương án có hiệu quả kiểm soát tương đương và đã đánh giá tổn thương lá',key='cost09_equivalence')
        if st.button('Tính chi phí chuẩn hóa',key='cost09_calc'):
            result=cost_comparison(*items,equivalent=checked)
            st.write(f"A: **{result['a']:,.0f} đ/100 m²** · B: **{result['b']:,.0f} đ/100 m²**")
            if result['saving'] is None:
                st.info('Chưa đủ căn cứ tính tỷ lệ tiết kiệm tương đương về hiệu quả (hoặc chi phí A bằng 0).')
            else:
                saving=result['saving']
                st.write(f"B {'thấp hơn' if saving>=0 else 'cao hơn'} A **{abs(saving):.1f}%** về chi phí, theo dữ liệu và xác nhận đã nhập.")
            st.caption('Máy tính hỗ trợ đối chiếu, chưa lưu thành hồ sơ thí nghiệm; không tự kết luận công thức tối ưu.')
