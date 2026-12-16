"""Streamlit dashboard for the AgriAI 09 survey workflow."""
from __future__ import annotations

import hashlib
import html
import json

import pandas as pd
import requests
import streamlit as st

from smart09 import (ASSESSMENT_COLORS, EXTRA_COSTS, FORMULATION_UNITS, SURVEY_THRESHOLDS,
                     analyze_with_openai, cost_comparison, formulation_cost,
                     get_summary, history_points, local_analysis, optimization, trend_analysis)
from trial_features import date_label
from trial_store import StorageError, photo_key
from sync09 import live_history, paid_analysis_enabled


def assessment_badge(level):
    if level is None:
        return "Chưa phân loại"
    text, background = ASSESSMENT_COLORS[level]
    return (f'<span style="color:{text};background:{background};padding:.2em .6em;'
            f'border-radius:.45em;font-weight:700">{level}</span>')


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
    leaf = summary["severity_distribution"] is not None
    multi_leaf = summary["mode"] == "multi_leaf"
    total, density = summary['total'], summary['density']
    with st.container(border=True):
        st.markdown('#### 🌿 Kết quả khảo sát từng '+('lá' if leaf else 'ảnh'))
        st.caption(f"{summary['photo_count']} ảnh · {summary['ai_completed']} ảnh có kết quả AI · {summary['manual_count']} ảnh có số đếm tay")
        with st.expander("Chi tiết nhận diện của lượt"):
            st.text(f"Mô hình {summary['model']} · ngưỡng {summary['threshold']}%")
        a,b=st.columns(2)
        a.metric('Tổng rệp quan sát' if leaf else 'Tổng vị trí đếm qua ảnh', f'{total:,} con' if total is not None else '—')
        if leaf or multi_leaf:
            b.metric("Mật độ trung bình", f"{density:.2f} con/lá" if density is not None else "—")
            label = "Đánh giá chung tạm tính" if summary["provisional"] else "Đánh giá chung"
            st.markdown(f"**{label}** · {assessment_badge(summary['overall_severity'])}", unsafe_allow_html=True)
            if density is not None:
                st.caption(f"{summary['assessed_aphids']} rệp trên {summary['assessed_leaves']} lá đủ dữ liệu.")
        else:
            b.metric("Ảnh có số đếm", f"{summary['valid_count']}/{summary['photo_count']}")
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
        if summary["provisional"]:
            st.warning("Đánh giá tạm tính. Một phần ảnh giữ lại chưa có đủ số rệp hoặc số lá, hoặc chưa có ảnh hợp lệ.")
        if multi_leaf:
            st.caption(f"{summary['missing_leaf_counts']} ảnh giữ lại chưa xác nhận số lá. "
                       "Mật độ dùng tổng rệp chia cho tổng lá từ các ảnh có đủ cả hai số. "
                       "Chưa phân loại từng lá vì chỉ có số rệp gộp theo ảnh.")
        elif not leaf:
            st.caption("Tổng chỉ là số vị trí qua các ảnh theo lô hoặc cây. Chưa tính mật độ con/lá.")
        if leaf and not summary['eligible']:
            st.caption('Để ghi vào chuỗi mật độ, cần mã quy trình, số đếm đầy đủ trên các ảnh giữ lại; chế độ một cây cần mã cây cố định.')
        if leaf:
            st.markdown(f"**Mức cao nhất đã ghi nhận** · {assessment_badge(summary['max_severity'])}", unsafe_allow_html=True)
            distribution = summary["severity_distribution"]
            st.markdown(" · ".join(f"{assessment_badge(level)} {count} lá" for level, count in distribution.items()),
                        unsafe_allow_html=True)
            if density is not None:
                st.write(f"AgriAI Engine ghi nhận {total} rệp trên {summary['valid_count']} lá có số đếm, "
                         f"trung bình {density:.2f} con/lá.")
        if leaf or multi_leaf:
            yellow, red = SURVEY_THRESHOLDS
            st.caption(f"Ngưỡng khảo sát minh họa: vàng từ {yellow}, đỏ từ {red} con/lá. Chưa phải ngưỡng xử lý đã kiểm định.")
        maximum = max(SURVEY_THRESHOLDS[-1], summary["max"] or 0)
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
            level = r["severity"]
            color = ASSESSMENT_COLORS[level][0] if level else "#64748b"
            assessment = assessment_badge(level) if leaf else ""
            width=100*count/maximum if count is not None else 0
            right.markdown(f'''<div style="padding:.3rem 0 .55rem;">
            <div style="display:flex;justify-content:space-between;gap:.5rem;font-weight:650;"><span>{label}</span><span>{assessment} <strong style="color:{color}">{value}</strong></span></div>
            <div style="height:10px;background:#dbe6df;border-radius:10px;margin:.45rem 0;overflow:hidden"><div style="width:{width:.2f}%;height:100%;background:{color};border-radius:10px;"></div></div></div>''',unsafe_allow_html=True)
            ai = r['ai'] if r['ai'] is not None else "—"
            manual = r['manual'] if r['manual'] is not None else "—"
            right.caption(f"{status} · AI {ai} · Đếm tay {manual}")
            if multi_leaf:
                right.caption(f"Số lá đã xác nhận: {r['leaf_count']}" if r["leaf_count"] else "Chưa xác nhận số lá")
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


def saved_number(values, key):
    value = values.get(key)
    return None if value is None else float(value)


def formulation_editor(groups, timepoints, records, save):
    by_id = {group["group_id"]: group for group in groups}
    periods = {str(point["timepoint_id"]): point["timepoint_code"] for point in timepoints
               if point["time_value"] > 0}
    with st.expander("Chi phí công thức O/T"):
        group_id = st.selectbox("Nhóm xử lý", list(by_id),
                               format_func=lambda key: by_id[key]["group_code"])
        group = by_id[group_id]
        previous = records.get(group_id, {})
        with st.form(f"formulation_cost_{group_id}"):
            data = {}
            data["formulation_id"] = st.text_input(
                "Mã công thức", str(previous.get("formulation_id") or group.get("formula") or group["group_code"]),
                max_chars=100)
            st.caption("Nhập 0 khi đã xác nhận chi phí bằng 0. Để trống khi chưa có dữ liệu.")
            units = list(FORMULATION_UNITS)
            for name, col in zip(("O", "T"), st.columns(2)):
                ingredient = previous.get(name, {})
                with col:
                    unit = st.selectbox(f"Đơn vị lượng {name}", units, units.index(ingredient.get("unit", "mL")))
                    price_unit = st.selectbox(f"Đơn vị tính giá {name}", units, units.index(ingredient.get("price_unit", "mL")))
                    data[name] = {"unit": unit, "price_unit": price_unit,
                                  "quantity": st.number_input(f"Lượng {name}", min_value=0., value=saved_number(ingredient, "quantity")),
                                  "price": st.number_input(f"Đơn giá {name} (₫/{price_unit})", min_value=0.,
                                                           value=saved_number(ingredient, "price"), key=f"price_{group_id}_{name}")}
            col, unit_col = st.columns([2, 1])
            data["final_volume"] = col.number_input("Thể tích thành phẩm thực tế", min_value=0., value=saved_number(previous, "final_volume"))
            volume_units = ["L", "mL"]
            data["volume_unit"] = unit_col.selectbox("Đơn vị thể tích", volume_units, volume_units.index(previous.get("volume_unit", "L")))
            for key, label in EXTRA_COSTS.items():
                data[key] = st.number_input(f"{label} (₫)", min_value=0., value=saved_number(previous, key))
            data["cost_scope_confirmed"] = st.checkbox(
                "Đã nhập đủ chi phí sản xuất, mục trống không phát sinh và các mục không trùng nhau",
                value=previous.get("cost_scope_confirmed", False))
            st.markdown("**Chi phí áp dụng đến mốc theo dõi (tùy chọn)**")
            st.caption("Tính trên tổng lượng thành phẩm đã dùng và các lần áp dụng đến đúng mốc. Chi phí áp dụng bổ sung chỉ gồm phần chưa tính trong chi phí sản xuất.")
            point_ids = [None, *periods]
            current = previous.get("application_period")
            data["application_period"] = st.selectbox("Mốc chốt chi phí", point_ids,
                index=point_ids.index(current) if current in point_ids else 0,
                format_func=lambda point: periods.get(point, "Chưa chọn"))
            data["used_liters"] = st.number_input("Tổng lượng đã dùng (L)", min_value=0., value=saved_number(previous, "used_liters"))
            data["area"] = st.number_input("Diện tích được xử lý (m²)", min_value=0., value=saved_number(previous, "area"))
            data["application_cost"] = st.number_input("Chi phí áp dụng bổ sung (₫)", min_value=0., value=saved_number(previous, "application_cost"))
            submitted = st.form_submit_button("Lưu chi phí công thức")
        if submitted:
            try:
                if not data["formulation_id"].strip():
                    raise ValueError("Cần nhập mã công thức.")
                if any(data[key] is not None for key in ("used_liters", "area", "application_cost")) and not data["application_period"]:
                    raise ValueError("Chọn mốc chốt chi phí áp dụng.")
                formulation_cost(data)
                save(group_id, data)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.rerun()
        if previous:
            calc = formulation_cost(previous)
            ratio = calc["ratio"]
            if ratio is None:
                st.caption("Chưa tính được tỷ lệ O:T. Cần hai lượng cùng loại đơn vị và tổng lượng lớn hơn 0.")
            else:
                o, t = ratio
                st.write(f"Tỷ lệ O:T = **{o/t:.4g}:1**" if t else "**T chỉ bằng 0; công thức chỉ có O.**")
            st.write(f"O: **{money(calc['ingredients']['O'])}** · T: **{money(calc['ingredients']['T'])}** · Tổng mẻ: **{money(calc['total'])}**")
            st.write(f"Chi phí/lít: **{money(calc['per_liter'])}** · Chi phí/100 m²: **{money(calc['per_area'])}**")


def money(value):
    return f"{value:,.0f} ₫" if value is not None else "Chưa đủ dữ liệu"


def formulation_rankings(rows, records, point):
    st.markdown("#### Công thức ở mốc " + str(point["timepoint_code"]))
    st.caption("Hiệu chỉnh Henderson–Tilton dùng trung bình các lần lặp có cùng mã ở hai mốc. "
               "Kết quả là thay đổi mật độ tương đối so với đối chứng; chưa phải ước lượng tử vong hay bằng chứng hiệp đồng.")
    basis = st.radio("Đơn vị so sánh chi phí", ("₫/100 m² đến mốc", "₫/L thành phẩm"), horizontal=True)
    spent = basis.startswith("₫/100")
    table = []
    for row in rows:
        record = records.get(row["group_id"])
        calc = formulation_cost(record) if record else {}
        area = calc.get("per_area") if record and record.get("application_period") == str(point["timepoint_id"]) else None
        row.update(cost=area if spent else calc.get("per_liter"),
                   label=f"{row['group']} · {record['formulation_id'] if record else row['formula']}")
        table.append({"Công thức": row["label"], "T0 (rệp/lá)": row["before"],
                      "Hiện tại (rệp/lá)": row["after"], "Lần lặp T0 / hiện tại": row["replicates"],
                      "Giảm hiệu chỉnh (%)": row["efficacy"], "₫/L": calc.get("per_liter"), "₫/100 m²": area})
    if table:
        st.dataframe(pd.DataFrame(table), hide_index=True)
    if not rows:
        st.info("Chưa đủ nhóm xử lý để xác định công thức tối ưu.")
        return
    labels = {row["group_id"]: row["label"] for row in rows}
    chosen = st.multiselect("Nhóm có thể đối chiếu", list(labels), default=list(labels),
                            format_func=labels.__getitem__, key=f"cohort_{point['timepoint_id']}")
    rows = [row for row in rows if row["group_id"] in chosen]
    cohort_key = hashlib.sha256(repr((chosen, basis, [(r["efficacy"], r["cost"]) for r in rows])).encode()).hexdigest()[:16]
    confirmed = st.checkbox("Xác nhận các nhóm đang xét có điều kiện và cách lấy mẫu tương đương; chi phí dùng cùng phạm vi và mặt bằng giá",
                            key=f"equivalent_{point['timepoint_id']}_{cohort_key}")
    if not confirmed:
        st.info("Chưa đủ căn cứ xếp hạng. Xác nhận điều kiện tương đương, hoặc xem từng nhóm trong bảng.")
        return
    if not spent:
        st.caption("Xếp theo chi phí sản xuất/lít. Chỉ dùng để chọn phương án nếu nhu cầu thành phẩm tương đương.")
    target = st.number_input("Mục tiêu giảm mật độ hiệu chỉnh (%)", max_value=100., value=None)
    result = optimization(rows, target if target is not None else float("inf"))
    if not result["efficacy"]:
        st.info("Chưa xác định được công thức tối ưu. Thiếu đối chứng hợp lệ hoặc chưa đủ lần lặp có cùng mã ở T0 và mốc đang xét.")
        return
    def describe(items):
        return ", ".join(f"{row['label']} ({row['efficacy']:.1f}%)" for row in items)

    st.markdown("#### Kết luận AgriAI Engine")
    if len([row for row in rows if row["efficacy"] is not None]) >= 2:
        st.write("**A. Hiệu lực cao nhất** · " + describe(result["efficacy"]))
    else:
        st.info("Chỉ một nhóm có ước lượng hiệu lực hợp lệ. Chưa đủ để xếp hạng hiệu lực.")
    if len(result["comparable"]) < 2:
        st.info("Chưa xác định được công thức tối ưu theo chi phí và hiệu lực. Cần ít nhất hai nhóm có đủ cả hai chỉ tiêu.")
        return
    ranked = sorted(result["comparable"], key=lambda row: (row["cost"], -row["efficacy"]))
    st.write("**B. Chi phí thấp nhất trong các nhóm đủ dữ liệu** · "
             + describe(result["cost"]) + f" · {money(ranked[0]['cost'])} theo đơn vị đã chọn.")
    if target is not None:
        meeting = result["target"]
        st.write(f"**C. Rẻ nhất đạt mục tiêu {target:g}%** · " +
                 (describe(meeting) + f" · {money(meeting[0]['cost'])}" if meeting else "Chưa có nhóm đạt mục tiêu."))
    st.write("**D. Nhóm Pareto để kiểm chứng tiếp** · " + describe(result["pareto"]))
    criteria = {"Hiệu lực cao nhất": "efficacy", "Chi phí thấp nhất": "cost",
                "Chi phí thấp nhất đạt mục tiêu": "target"}
    criterion = st.selectbox("Tiêu chí đề xuất", list(criteria), index=None, placeholder="Chọn tiêu chí đánh giá")
    if criterion:
        recommended = result[criteria[criterion]]
        st.write("**E. Đề xuất theo tiêu chí đã chọn** · " + (describe(recommended) if recommended else "Chưa có phương án phù hợp."))
    best_efficacy = min(ranked, key=lambda row: (-row["efficacy"], row["cost"]))
    economical = ranked[0]
    st.caption(f"So với {economical['label']}, {best_efficacy['label']} chênh "
               f"{best_efficacy['efficacy']-economical['efficacy']:+.1f} điểm phần trăm và "
               f"{best_efficacy['cost']-economical['cost']:+,.0f} {basis}. "
               f"Đủ chi phí và hiệu lực: {len(ranked)}/{len(rows)} nhóm. Cần kiểm chứng độ lặp lại trước khi áp dụng.")
    frame = pd.DataFrame([{"Công thức": row["label"], basis: row["cost"], "Hiệu chỉnh (%)": row["efficacy"],
                           "Chi phí/điểm %": row["cost"] / row["efficacy"] if row["efficacy"] > 0 else None}
                          for row in ranked])
    with st.expander("Xếp hạng và chi phí trên mỗi điểm phần trăm"):
        col_a, col_b = st.columns(2)
        col_a.dataframe(frame, hide_index=True)
        col_b.dataframe(frame.sort_values("Hiệu chỉnh (%)", ascending=False), hide_index=True)
    st.vega_lite_chart(frame, {
        "mark": {"type": "point", "filled": True, "size": 90},
        "encoding": {"x": {"field": basis, "type": "quantitative"},
                     "y": {"field": "Hiệu chỉnh (%)", "type": "quantitative"},
                     "color": {"field": "Công thức", "type": "nominal"},
                     "tooltip": [{"field": field} for field in ("Công thức", basis, "Hiệu chỉnh (%)")]},
    })
