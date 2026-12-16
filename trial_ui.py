"""Phone-friendly journal and a separate review workspace."""

import io
import hashlib
import json
import uuid

from smart09 import configure_survey, persist_summary, build_summary, class_filter, set_photo_leaf_count, update_survey_record
from smart_ui09 import assessment_badge, survey_dashboard, trend_panel
from sync09 import current_summary, paid_analysis_enabled, single_run, accept_single

import pandas as pd
import requests
import streamlit as st
from PIL import Image

from trial_features import (
    BATCH_MODES, BOX_FIELDS, RoboflowBatchError, apply_visit_threshold, approve_model, approve_review, batch_photo_label, benchmark,
    checked_boxes, clear_photo_reference, date_label, garden_facts, integer_count, luna_order, paint_boxes, reviewed_set,
    photo_references, run_detection, run_detection_batch, run_key, save_observation,
    save_photo_reference, suggest_visit_threshold,
)
from trial_store import LEVELS, StorageError, image_bytes, photo_key, save_photo


PAGE = 6


def navigate(key, listing, size=PAGE):
    page = st.session_state.get(key, 0)
    columns = st.columns(3)
    if columns[0].button("Trang trước", disabled=page == 0, key=f"{key}_back"):
        st.session_state[key] = page - 1
        st.rerun()
    columns[1].caption(f"Trang {page + 1}")
    if columns[2].button("Trang sau", disabled=len(listing) <= size, key=f"{key}_next"):
        st.session_state[key] = page + 1
        st.rerun()
    return listing[:size]


def photo_preview(store, photo_id, *, boxes=None, key, show_full=False):
    meta = store.get("image", photo_id)
    if not meta:
        st.caption("Chưa tìm thấy hồ sơ ảnh.")
        return
    thumb = Image.open(io.BytesIO(store.get_object(photo_key(photo_id, True))))
    dimensions = meta["body"]["width"], meta["body"]["height"]
    if boxes is not None:
        original_col, annotated_col = st.columns(2)
        original_col.image(thumb, caption="Ảnh gốc")
        annotated_col.image(paint_boxes(thumb, dimensions, boxes), caption="Ảnh có khung AI")
    else:
        st.image(thumb, width=400, caption="Ảnh gốc")
    label = "Mở ảnh đầy đủ để kiểm tra" if show_full else "Chuẩn bị tải ảnh gốc"
    if st.button(label, key=f"{key}_prepare"):
        st.session_state[f"{key}_download_ready"] = True
    if st.session_state.get(f"{key}_download_ready"):
        mime = meta["body"]["mime"]
        ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[mime]
        original = store.get_object(photo_key(photo_id))
        if show_full:
            image, _ = image_bytes(original)
            if boxes is not None:
                original_col, annotated_col = st.columns(2)
                original_col.image(image, caption="Ảnh gốc đầy đủ")
                annotated_col.image(paint_boxes(image, dimensions, boxes), caption="Ảnh có khung AI đầy đủ")
            else:
                st.image(image, caption="Ảnh gốc đầy đủ")
        st.download_button(
            "Tải ảnh gốc", original, f"{photo_id[:12]}.{ext}",
            mime=mime, key=f"{key}_download", on_click="ignore",
        )


def safe_run(store, photo_id, model, threshold, infer, classes):
    try:
        return run_detection(store, photo_id, model, threshold, infer, classes)
    except (ValueError, StorageError, RoboflowBatchError) as exc:
        st.error(str(exc))
    except Exception:
        st.error("Chưa nhận được kết quả Roboflow. Kiểm tra khóa, mã mô hình và kết nối rồi thử lại.")
    return None


def garden_details(row):
    body = row["body"]
    st.text(f"{date_label(row['stamp'])} · {body['level'] or 'Chưa ghi mức rệp'}")
    if body["manual_count"] is not None:
        label = "Số đếm tay ghi cho cả lượt" if body.get("photo_batch") else "Số đếm tay"
        st.text(f"{label}: {body['manual_count']} con")
    if sample := body.get("leaf_sample"):
        density = sample["total"] / sample["leaves"]
        st.text(f"Mẫu {sample['method']}: {sample['total']} con / {sample['leaves']} lá ({density:.3g} con/lá)")
    if body["note"]:
        st.text(f"Ghi chú: {body['note']}")


def explanation_panel(store, plot_id, settings):
    mode = "Giải thích theo mẫu"
    api_key = settings("OPENAI_API_KEY")
    if paid_analysis_enabled(settings):
        mode = st.radio(
            "Cách giải thích", [mode, "Trình bày bằng OpenAI (có phí)"],
            horizontal=True, key=f"explain_mode_{plot_id}",
        )
    if mode == "Trình bày bằng OpenAI (có phí)":
        st.caption("Khi bấm nút, các ghi nhận gần nhất và ghi chú của lô được gửi đến OpenAI.")
    output_key = f"explanation_{plot_id}"
    if st.button("Giải thích kết quả", key=f"explain_{plot_id}"):
        records = store.list("observation", scope=plot_id, limit=5)
        facts = garden_facts(records)
        label = "Giải thích theo mẫu"
        if mode == "Trình bày bằng OpenAI (có phí)" and records:
            try:
                facts = luna_order(facts, api_key, settings("OPENAI_MODEL"))
                label = "OpenAI sắp xếp diễn giải từ các ghi nhận"
            except (requests.RequestException, ValueError, KeyError, TypeError):
                st.warning("Phiên gọi OpenAI chưa thành công. Đang dùng phần giải thích theo mẫu.")
        st.session_state[output_key] = (label, facts, records[0]["id"] if records else None)
    if output_key in st.session_state:
        label, facts, last = st.session_state[output_key]
        latest = store.list("observation", scope=plot_id, limit=1)
        if latest and latest[0]["id"] != last:
            st.caption("Đã có ghi nhận mới. Bấm Giải thích kết quả để cập nhật.")
            return
        st.caption(label + " · tối đa 5 lần ghi gần nhất")
        for fact in facts:
            st.text(fact)


def visit_threshold_panel(store, row, selected, selected_label, model, threshold, infer, classes):
    visit_id = row["id"]
    key = f"batch_{visit_id}"
    references = photo_references(store, row)
    excluded = set((row["body"].get("survey09") or {}).get("excluded", []))
    calibration_refs = [item for item in references if item["photo_id"] not in excluded]
    selected_reference = next((item for item in references if item["photo_id"] == selected), None)
    with st.form(f"{key}_reference_{selected}"):
        value = str(selected_reference["body"]["manual_count"]) if selected_reference else ""
        count = st.text_input(f"Số rệp đếm tay · {selected_label}", value=value, placeholder="Có thể nhập 0")
        add = st.form_submit_button("Lưu số đếm của ảnh mẫu")
    if add:
        try:
            save_photo_reference(store, row, selected, count)
            cfg = row["body"].get("survey09") or {}
            analysis = cfg.get("analysis") or {"model": model, "threshold": threshold, "classes": class_filter(classes)}
            persist_summary(store, visit_id, analysis["model"], analysis["threshold"], ",".join(analysis["classes"]))
        except (StorageError, ValueError) as exc:
            st.error(str(exc))
        else:
            st.session_state.pop(f"{key}_calibration", None)
            st.rerun()

    if selected_reference and st.button("Bỏ số đếm tay của ảnh này", key=f"{key}_clear_{selected}"):
        clear_photo_reference(store, row, selected)
        cfg = row["body"].get("survey09") or {}
        analysis = cfg.get("analysis") or {"model": model, "threshold": threshold, "classes": class_filter(classes)}
        persist_summary(store, visit_id, analysis["model"], analysis["threshold"], ",".join(analysis["classes"]))
        st.session_state.pop(f"{key}_calibration", None)
        st.rerun()
    with st.expander("Gợi ý ngưỡng từ ảnh đếm tay"):
        st.caption(f"Đã có {len(references)} ảnh mẫu đếm tay trong lượt. Số đếm tay được ưu tiên trong thống kê; số AI vẫn giữ nguyên.")
        fingerprint = (model, classes, threshold, tuple((item["photo_id"], item["body"]["manual_count"]) for item in calibration_refs))
        if st.button("Gợi ý ngưỡng cho lượt", disabled=not calibration_refs, key=f"{key}_suggest"):
            try:
                with st.spinner("Đang đối chiếu các ngưỡng trên ảnh mẫu..."):
                    suggestion = suggest_visit_threshold(store, calibration_refs, model, threshold, infer, classes)
            except (StorageError, ValueError) as exc:
                st.error(str(exc))
            except Exception:
                st.error("Chưa lấy được dự đoán cho ảnh mẫu. Kiểm tra kết nối Roboflow rồi thử lại.")
            else:
                st.session_state[f"{key}_calibration"] = (fingerprint, suggestion)
        calibration = st.session_state.get(f"{key}_calibration")
        if not calibration or calibration[0] != fingerprint:
            return
        suggestion = calibration[1]
        if suggestion["tied"] == suggestion["candidates"]:
            st.info("Các ngưỡng đã thử cho cùng sai lệch trên ảnh mẫu. Hãy giữ ngưỡng hiện tại hoặc thêm ảnh đếm tay.")
            return
        suggested = suggestion["threshold"]
        st.write(
            f"Gợi ý **{suggested}%** · lệch trung bình **{suggestion['mean_absolute_error']:.2f} con/ảnh** "
            f"trên {suggestion['sample_count']} ảnh mẫu."
        )
        if suggestion["sample_count"] < 3:
            st.caption("Gợi ý tạm thời từ ít hơn 3 ảnh. Thêm ảnh mẫu đa dạng trước khi áp dụng rộng.")
        st.caption("Sai lệch được tính theo số đếm. Có thể mở từng ảnh để kiểm tra các khung nhận nhầm hoặc bỏ sót.")
        if st.button("Dùng ngưỡng gợi ý cho lượt", key=f"{key}_apply"):
            apply_visit_threshold(store, visit_id, model, suggestion)
            st.session_state[f"{key}_pending_threshold"] = suggested
            st.rerun()


def single_photo_manual_count(store, row, key):
    value = row["body"].get("manual_count")
    with st.form(f"single_manual_{key}_{row['id']}"):
        entered = st.text_input("Số đếm tay của ảnh", value="" if value is None else str(value))
        submitted = st.form_submit_button("Lưu số đếm tay")
    if submitted:
        try:
            count = integer_count(entered)
            latest = store.get("observation", row["id"])
            if not latest or latest["photo_id"] != row["photo_id"]:
                raise ValueError("Ghi nhận ảnh đã thay đổi. Mở lại ghi nhận trước khi lưu.")
            update_survey_record(store, latest, {**latest, "body": {**latest["body"], "manual_count": count}})
        except (StorageError, ValueError) as exc:
            st.error(str(exc))
        else:
            st.rerun()


def execute_batch(store, row, active_model, threshold, infer, classes):
    cfg = row["body"].get("survey09") or {}
    excluded = set(cfg.get("excluded", []))
    ids = [i for i in row["body"]["photo_batch"]["photo_ids"] if i not in excluded]
    error = ""
    if ids:
        progress = st.progress(0, text=f"0/{len(ids)} ảnh ở ngưỡng {threshold}%")
        try:
            run_detection_batch(store, ids, active_model, threshold, infer, classes,
                on_progress=lambda count,total:progress.progress(count/total,text=f"{count}/{total} ảnh ở ngưỡng {threshold}%"))
        except (StorageError, ValueError, RoboflowBatchError) as exc:
            error = str(exc)
        except Exception:
            error = "Chưa nhận đủ kết quả Roboflow. Bấm phân tích lại để tiếp tục những ảnh còn thiếu."
    # Persist partial results too. Missing results never become zero counts.
    summary = persist_summary(store, row["id"], active_model, threshold, classes)
    return summary, error


def garden_photo_batch(store, row, active_model, infer, settings):
    batch = row["body"]["photo_batch"]
    batch_id = row["id"]
    photo_ids = batch["photo_ids"]
    st.markdown(f"**Lượt {batch_id[:8].upper()} · {len(photo_ids)} ảnh**")
    st.caption(BATCH_MODES[batch["mode"]])
    page_key = f"batch_{batch_id}"
    cfg = row["body"].get("survey09") or {}
    all_labels = {i:batch_photo_label(batch["mode"], n) for n,i in enumerate(photo_ids,1)}
    if cfg.get("plant") and batch["mode"] == "leaf":
        all_labels={i:f"Ảnh {n:02d} · {cfg['plant']} · L{n:02d}" for n,i in enumerate(photo_ids,1)}
    with st.expander("Quy trình, mã cây và loại ảnh không hợp lệ"):
        with st.form(f"config09_{batch_id}"):
            protocol=st.text_input("Mã quy trình khảo sát ảnh", value=cfg.get("protocol", ""), max_chars=100,
                help="Chỉ dùng lại cùng mã nếu cùng cách chọn lá, cùng vùng lá và cùng cách đếm. Để trống nếu chưa có quy trình.")
            plant=st.text_input("Mã cây cố định (tùy chọn)",value=cfg.get("plant", ""),max_chars=100,disabled=batch["mode"]!="leaf",
                help="Nhập mã nhãn thật ngoài vườn. Không tự nhận dạng cùng cây từ ảnh.")
            excluded=st.multiselect("Ảnh không dùng để thống kê (trùng lá, che khuất, ảnh lỗi)",photo_ids,default=cfg.get("excluded",[]),format_func=all_labels.__getitem__)
            if st.form_submit_button("Lưu cấu hình lượt"):
                try:
                    configure_survey(store,batch_id,protocol=protocol,plant=plant,excluded=excluded)
                except (StorageError, ValueError) as exc:
                    st.error(str(exc))
                else:
                    st.rerun()
        st.caption("Cảnh báo mờ, sáng/tối và giống ảnh chỉ là gợi ý. Hãy tự xác nhận ảnh cần loại; ảnh gốc vẫn lưu.")
    offset = PAGE * st.session_state.get(page_key, 0)
    visible = navigate(page_key, photo_ids[offset:offset+PAGE+1])
    classes = settings("ROBOFLOW_APHID_CLASSES") or "aphid,rệp,rep"
    pending_threshold = st.session_state.pop(f"{page_key}_pending_threshold", None)
    applied = row["body"].get("visit_threshold")
    previous=cfg.get("analysis") or {}
    slider_key = f"{page_key}_{active_model}_threshold"
    if pending_threshold is not None:
        st.session_state[slider_key] = pending_threshold
    elif slider_key not in st.session_state:
        st.session_state[slider_key] = applied["value"] if applied and applied["model"] == active_model else (previous["threshold"] if previous.get("model")==active_model else 25)
    threshold = st.slider("Ngưỡng tin cậy chung (%)",1,99,key=slider_key,
        help="Ngưỡng nhận diện, khác với mức cảnh báo mật độ. Bấm phân tích để áp dụng cho lượt.")
    summary = current_summary(store,row,active_model,threshold,classes) if cfg.get("analysis") else None
    if st.button("Phân tích cả lượt ảnh",key=f"{page_key}_run",type="primary"):
        with st.spinner("Đang xử lý lượt ảnh..."):
            summary,error=execute_batch(store,row,active_model,threshold,infer,classes)
        if error:
            st.warning(error)
        row=store.get("observation",batch_id) or row
    # Existing version-08 runs can be summarized without calling Roboflow.
    if summary is None:
        candidate=build_summary(store,row,active_model,threshold,classes)
        summary=candidate
        st.caption("Bảng xem trước từ kết quả có sẵn; chưa ghi vào lịch sử mật độ.")
        if candidate["valid_count"]:
            if st.button("Lưu tổng hợp từ kết quả đã có",key=f"{page_key}_import09"):
                summary=persist_summary(store,batch_id,active_model,threshold,classes)
                st.rerun()
    if summary and (summary["model"]!=active_model or summary["threshold"]!=threshold):
        st.info("Bảng dưới đang hiển thị lần phân tích đã lưu. Bấm Phân tích cả lượt ảnh để dùng cấu hình mới.")
    survey_dashboard(store,summary,batch_id,visible_ids=set(visible))
    st.markdown("##### Kiểm tra ảnh và sửa số đếm")
    st.caption("Nếu nhiều ảnh chụp cùng một lá, giữ một ảnh và loại các ảnh còn lại khỏi thống kê.")
    selected=st.selectbox("Xem ảnh trong lượt",visible,format_func=all_labels.__getitem__,key=f"{page_key}_selected_{offset}")
    display_model = summary["model"] if summary else active_model
    display_threshold = summary["threshold"] if summary else threshold
    display_classes = ",".join(summary["classes"]) if summary else classes
    run=store.get("run",run_key(selected,display_model,display_threshold))
    if run and run["body"].get("class_filter") != class_filter(display_classes):
        run = None
    result = next(item for item in summary["rows"] if item["photo_id"] == selected)
    ai, manual, accepted = [result[field] if result[field] is not None else "—" for field in ("ai", "manual", "count")]
    st.write(f"AI **{ai}** · Đếm tay **{manual}** · Dùng **{accepted}**")
    if batch["mode"] in {"leaf", "leaf_plot"}:
        st.markdown(assessment_badge(result["severity"]), unsafe_allow_html=True)
    elif batch["mode"] == "multi_leaf":
        with st.form(f"{page_key}_leaf_count_{selected}"):
            leaves = st.text_input("Số lá khác nhau trong ảnh", value=str(result["leaf_count"] or ""),
                                  help="Chỉ nhập khi đã xác nhận số lá và các lá này không lặp ở ảnh khác trong lượt.")
            submitted_leaves = st.form_submit_button("Lưu số lá trong ảnh")
        if submitted_leaves:
            try:
                set_photo_leaf_count(store, batch_id, selected, leaves)
            except (StorageError, ValueError) as exc:
                st.error(str(exc))
            else:
                st.rerun()
    st.caption("Đã loại khỏi thống kê" if result["status"] == "excluded" else
               "Đã nhận diện" if run else "Chưa có kết quả AI ở cấu hình này")
    if run:
        with st.expander("Mô hình và ngưỡng của ảnh"):
            st.text(f"AI {display_model} · {run['body']['count']} vị trí trong ảnh · ngưỡng {display_threshold}%")
    photo_preview(store,selected,boxes=run["body"]["boxes"] if run else None,key=f"{page_key}_{selected}",show_full=True)
    visit_threshold_panel(store,row,selected,all_labels[selected],active_model,threshold,infer,classes)


def preview_uploads(uploaded, mode, key):
    unique = {}
    for item in uploaded:
        unique.setdefault(hashlib.sha256(item.getbuffer()).digest(), item)
    items = list(unique.values())
    st.caption(f"{len(items)} ảnh khác nhau. Dùng nút × trong ô tải ảnh để bỏ tệp trước khi lưu.")
    with st.expander("Xem ảnh thu nhỏ và mã dự kiến", expanded=True):
        pages = (len(items) + PAGE - 1) // PAGE
        page = st.selectbox("Trang ảnh đã chọn", range(pages), format_func=lambda i: str(i+1),
                            key=f"{key}_preview_page") if pages > 1 else 0
        start = page * PAGE
        for offset in range(start, min(start+PAGE, len(items)), 3):
            for col, index in zip(st.columns(3), range(offset, min(offset+3, start+PAGE, len(items)))):
                item = items[index]
                try:
                    with Image.open(io.BytesIO(item.getvalue())) as thumb:
                        thumb.thumbnail((240, 240))
                        col.image(thumb.copy(), caption=batch_photo_label(mode, index+1))
                except (OSError, Image.DecompressionBombError):
                    col.caption(f"{batch_photo_label(mode, index+1)} · không xem trước được")


def render_garden(store, active_model, infer, settings):
    st.subheader("Theo dõi vườn · AgriAI 09")
    st.caption(f"Lưu trên {store.label}.")
    notice = st.session_state.pop("trial_notice", None)
    if notice:
        st.success(notice[0])
        if notice[1]:
            st.warning(notice[1])
    # Search restricts the working list on large shared installations.
    plot_search = st.text_input("Tìm lô theo tên", placeholder="Để trống để xem các lô gần đây", max_chars=100)
    if plot_search.strip():
        from trial_features import clean_name, key_for
        found = store.get("plot", key_for(clean_name(plot_search, "tên lô").casefold()))
        plots = [found] if found else []
    else:
        plots = store.list("plot", limit=40)
    last = st.session_state.get("trial_last_plot")
    if last and all(item["id"] != last for item in plots) and not plot_search:
        found = store.get("plot", last)
        if found:
            plots.insert(0, found)
    names = {item["id"]: item["body"]["name"] for item in plots}
    options = [*names, None]
    selected = st.selectbox(
        "Chọn lô", options, index=options.index(last) if last in names else 0,
        format_func=lambda key: names[key] if key else "Thêm lô mới",
    )
    recent = store.list("observation", scope=selected, limit=1) if selected else []
    prior_cfg = ((recent[0]["body"].get("survey09") or {}) if recent else {})
    prior_mode = (recent[0]["body"].get("photo_batch") or {}).get("mode", "plot") if recent else "leaf_plot"
    if recent:
        st.caption("Lần kiểm tra trước")
        garden_details(recent[0])
    if st.session_state.get("trial_form_plot") != selected:
        st.session_state["trial_form_plot"] = selected
        st.session_state.pop("trial_form_id", None)
    form_id = st.session_state.setdefault("trial_form_id", uuid.uuid4().hex)
    # Explicit widget keys isolate the next form after a committed save.
    def field(name):
        return f"{form_id}_{name}"

    st.markdown("#### 📷 Khảo sát mới")
    st.caption("Chọn lô một lần, tải nhiều ảnh, lưu và phân tích. Mỗi ảnh một lá riêng nếu muốn tự tính con/lá.")
    batch_mode = st.selectbox(
        "Cách đánh mã ảnh trong lượt", tuple(BATCH_MODES),
        format_func=BATCH_MODES.__getitem__, index=list(BATCH_MODES).index(prior_mode) if prior_mode in BATCH_MODES else 0,
        key=field("batch_mode"),
        help="Chụp mỗi lá một lần. Với ảnh nhiều lá, nhập số lá đã xác nhận cho từng ảnh sau khi lưu.",
    )
    uploaded = st.file_uploader(
        "Tải ảnh lá · tối đa 100 ảnh mỗi lượt", type=["jpg", "jpeg", "png", "webp"],
        accept_multiple_files=True, max_upload_size=15, key=field("upload"),
    )
    if uploaded and len(uploaded) <= 100 and sum(item.size for item in uploaded) <= 120 * 1024 * 1024:
        preview_uploads(uploaded, batch_mode, form_id)
    with st.form(form_id):
        name = names[selected] if selected else st.text_input("Tên lô", max_chars=100, key=field("name"))
        level = st.selectbox(
            "Mức rệp", (None, *LEVELS), key=field("level"),
            format_func=lambda item: item or "Chỉ ghi chú",
        )
        note = st.text_area(
            "Ghi chú", max_chars=1000, placeholder="Ví dụ: Cây không có thay đổi đáng kể.",
            key=field("note"),
        )
        with st.expander("Thiết lập khảo sát và chụp ảnh"):
            captured = st.camera_input("Chụp một ảnh", key=field("camera"))
            survey_method = st.text_input("Mã quy trình khảo sát ảnh (để theo dõi lịch sử)",
                value=prior_cfg.get("protocol", ""), max_chars=100, key=field("protocol"))
            survey_plant = st.text_input("Mã cây cố định (nếu chụp một cây)",
                value=prior_cfg.get("plant", "") if batch_mode == "leaf" else "",
                max_chars=100, key=field("plant"))
        with st.expander("Số đếm tay (tùy chọn)"):
            count = st.text_input("Số đếm tay",placeholder="Có thể nhập 0",key=field("count"),help="Số đếm của một ảnh hoặc cả lượt, không tự chia thành số từng lá.")
            use_ai = st.checkbox("Chạy AI sau khi lưu",disabled=not infer,key=field("ai"))
        with st.expander("Đếm theo mẫu để theo dõi mật độ (thủ công, tùy chọn)"):
            st.caption("Dùng cùng mã cho những lần kiểm tra cùng cách chọn lá và cách đếm. Đổi mã khi đổi cách lấy mẫu.")
            sample_method = st.text_input("Mã cách lấy mẫu", placeholder="Ví dụ: Mẫu A", max_chars=100, key=field("sample_method"))
            sample_leaves = st.text_input("Số lá đã đếm", key=field("sample_leaves"))
            sample_total = st.text_input(
                "Tổng số rệp trên mẫu lá", placeholder="Có thể nhập 0", key=field("sample_total"),
                help="Nhập tổng số rệp trên toàn bộ số lá đã đếm.",
            )
        quick = st.form_submit_button("Lưu & phân tích ngay",type="primary",disabled=not infer)
        submitted = st.form_submit_button("Lưu ghi nhận")
    if submitted or quick:
        use_ai = use_ai or quick
        media = [*uploaded, *([captured] if captured is not None else [])]
        use_batch = bool(media) and (len(media) > 1 or batch_mode != "plot" or quick)
        if use_ai and not media:
            st.error("Cần ảnh để chạy AI.")
        elif len(media)>100 or sum(item.size for item in media)>120*1024*1024:
            st.error("Mỗi lượt tối đa 100 ảnh và tổng 120 MiB. Chia nhỏ lượt ảnh để tránh quá tải.")
        else:
            try:
                row = save_observation(
                    store, name=name, level=level, note=note, count=count,
                    payload=media[0].getvalue() if media and not use_batch else None, observation_id=form_id,
                    sample_total=sample_total, sample_leaves=sample_leaves, sample_method=sample_method,
                    batch_payloads=(item.getvalue() for item in media) if use_batch else None,
                    batch_mode=batch_mode,survey_protocol=survey_method,survey_plant=survey_plant,
                )
            except (ValueError, StorageError) as exc:
                st.error(str(exc))
            else:
                warning = ""
                notice = "Đã lưu ghi nhận."
                if batch := row["body"].get("photo_batch"):
                    notice = f"Đã lưu một lượt gồm {len(batch['photo_ids'])} ảnh."
                    if batch["duplicates_skipped"]:
                        notice += f" Đã bỏ {batch['duplicates_skipped']} tệp trùng."
                    if use_ai:
                        try:
                            summary,warning=execute_batch(store,row,active_model,25,infer,settings("ROBOFLOW_APHID_CLASSES") or "aphid,rệp,rep")
                            notice += f" Có số đếm cho {summary['valid_count']}/{summary['photo_count']} ảnh."
                        except (ValueError,StorageError) as exc:
                            warning="Đã lưu ảnh; chưa lưu được bảng tổng hợp. "+str(exc)
                    elif infer:
                        notice += " Có thể phân tích ảnh theo nhóm trong lịch sử."
                elif use_ai:
                    result = safe_run(
                        store, row["photo_id"], active_model, 25, infer,
                        settings("ROBOFLOW_APHID_CLASSES") or "aphid,rệp,rep",
                    )
                    if result is None:
                        warning = "Ảnh đã lưu. Có thể chạy lại phân tích ở mục Phân tích ảnh rệp."
                    else:
                        accept_single(store,row,result)
                st.session_state["trial_last_plot"] = row["scope"]
                st.session_state[f"visit09_{row['scope']}"] = row["id"]
                st.session_state[f"last_visit09_{row['scope']}"] = row["id"]
                st.session_state[f"garden_page_{row['scope']}"] = 0
                st.session_state["trial_notice"] = (notice, warning)
                st.session_state.pop("trial_form_id", None)
                st.rerun()

    if not selected:
        return
    st.markdown("#### Lịch sử ghi nhận")
    key = f"garden_page_{selected}"
    history = store.list("observation",scope=selected,limit=PAGE+1,offset=PAGE*st.session_state.get(key,0))
    visible = navigate(key,history)
    if visible:
        by_id={r["id"]:r for r in visible}
        selection_key=f"visit09_{selected}"
        if st.session_state.get(selection_key) not in by_id:
            st.session_state[selection_key]=st.session_state.get(f"last_visit09_{selected}") if st.session_state.get(f"last_visit09_{selected}") in by_id else visible[0]["id"]
        chosen=st.selectbox("Chọn lượt cần xem",list(by_id),key=selection_key,
            format_func=lambda i:f"{date_label(by_id[i]['stamp'])} · {i[:8]} · {len((by_id[i]['body'].get('photo_batch') or {}).get('photo_ids',[]))} ảnh theo lượt")
        st.session_state[f"last_visit09_{selected}"]=chosen
        row=by_id[chosen]
        garden_details(row)
        if row["body"].get("photo_batch"):
            garden_photo_batch(store,row,active_model,infer,settings)
        elif photo_id:=row["photo_id"]:
            single_photo_manual_count(store, row, "garden")
            run=single_run(store,row,active_model,settings("ROBOFLOW_APHID_CLASSES") or "aphid,rệp,rep")
            if run:
                body=run["body"]
                st.text(f"AI {body['model']} · {body['count']} vị trí · ngưỡng {body['threshold']}%")
            photo_preview(store,photo_id,boxes=run["body"]["boxes"] if run else None,key=f"history_{row['id']}")
    trend_panel(store,selected,settings)
    with st.expander("Giải thích ghi chú và lịch sử định tính"):
        explanation_panel(store,selected,settings)


def review_panel(store, infer, models, classes):
    with st.expander("Thêm ảnh để thử mô hình hoặc gán nhãn"):
        upload = st.file_uploader("Ảnh lá gốc", type=["jpg", "jpeg", "png", "webp"], key="review_upload")
        if st.button("Lưu ảnh vào kho", disabled=upload is None):
            photo = save_photo(store, upload.getvalue())
            st.session_state["review_photo"] = photo["id"]
            st.success(f"Đã lưu ảnh {photo['id'][:12]}.")
    mode = st.radio("Nguồn ảnh", ("Ảnh cần rà soát", "Tất cả ảnh"), horizontal=True)
    page_key = f"review_images_{mode}"
    source = "review_queue" if mode == "Ảnh cần rà soát" else "image"
    page_rows = store.list(source, limit=PAGE + 1, offset=PAGE * st.session_state.get(page_key, 0))
    photos = {item["id"]: item for item in navigate(page_key, page_rows)}
    if last := st.session_state.get("review_photo"):
        if last not in photos and (image := store.get("image", last)):
            photos[last] = image
    if not photos:
        st.info("Chưa có ảnh trong danh sách này.")
        return

    def photo_label(photo_id):
        item = photos[photo_id]
        if item["kind"] == "review_queue":
            review = store.get("review", photo_id)
            state = "Đã duyệt" if review and review["stamp"] >= item["stamp"] else "Cần rà soát"
            return f"{photo_id[:12]} · {state}"
        return photo_id[:12]

    photo_id = st.selectbox("Ảnh", list(photos), format_func=photo_label)
    queued = store.get("review_queue", photo_id)
    if queued:
        st.caption("Số đếm tay đã ghi trên ảnh: " + ", ".join(map(str, queued["body"]["manual_counts"])))
    meta = store.get("image", photo_id)["body"]
    model = st.selectbox("Mô hình chạy thử", models, key="review_trial_model")
    threshold = st.slider("Ngưỡng dự đoán (%)", 1, 99, 25, key="review_threshold")
    if st.button("Chạy mô hình trên ảnh này", disabled=not infer):
        if safe_run(store, photo_id, model, threshold, infer, classes):
            st.success("Đã lưu lần phân tích.")
    runs = store.list("run", photo_id=photo_id, limit=25)
    by_id = {run["id"]: run for run in runs}
    selected_run = st.selectbox(
        "Khung AI để đối chiếu", [None, *by_id],
        index=1 if runs else 0,
        format_func=lambda key: (
            f"{by_id[key]['body']['model']} · {by_id[key]['body']['threshold']}% · {by_id[key]['body']['count']} khung"
            if key else "Ảnh gốc thu nhỏ"
        ),
    )
    prediction = by_id[selected_run]["body"]["boxes"] if selected_run else []
    photo_preview(store, photo_id, boxes=prediction, key=f"review_preview_{photo_id}", show_full=True)
    approved = store.get("review", photo_id)
    if approved:
        st.caption(f"Đã duyệt {len(approved['body']['boxes'])} khung bởi {approved['body']['reviewer']}.")
    with st.expander("Sửa và duyệt khung"):
        st.caption(
            f"Tọa độ theo ảnh gốc {meta['width']} × {meta['height']} px. "
            "Thêm hàng để bổ sung rệp bỏ sót. Chọn hàng rồi xóa để bỏ khung nhầm."
        )
        starting = approved["body"]["boxes"] if approved else prediction
        editor_key = f"boxes_{photo_id}_{selected_run}_{approved['stamp'] if approved else ''}"
        edited = st.data_editor(
            pd.DataFrame(starting, columns=BOX_FIELDS, dtype=float), num_rows="dynamic",
            hide_index=True, key=editor_key,
        ).to_dict("records")
        if st.button("Xem khung đã sửa", key=f"labels_preview_{photo_id}"):
            boxes = checked_boxes(edited, meta["width"], meta["height"])
            thumb = Image.open(io.BytesIO(store.get_object(photo_key(photo_id, True))))
            st.image(paint_boxes(thumb, (meta["width"], meta["height"]), boxes, "#24ae61"), width=400)
        with st.form(f"approval_{photo_id}"):
            plant = st.text_input("Mã cây duy nhất", value=approved["body"]["plant"] if approved else "", max_chars=100)
            split = st.selectbox(
                "Tập dữ liệu", ("train", "test"), index=int(bool(approved and approved["scope"] == "test")),
                format_func=lambda value: "Huấn luyện" if value == "train" else "Kiểm tra từ cây giữ riêng",
            )
            reviewer = st.text_input("Người duyệt", max_chars=100)
            confirmed = st.checkbox("Đã xem toàn bộ ảnh và đối chiếu từng khung")
            approved_button = st.form_submit_button("Duyệt khung")
        if approved_button:
            if confirmed:
                approve_review(store, photo_id, plant, split, edited, reviewer)
                st.rerun()
            else:
                st.error("Hãy xác nhận đã đối chiếu các khung trong ảnh.")


def benchmark_panel(store, infer, models, classes):
    if len(models) < 2:
        st.info("Cấu hình ROBOFLOW_CANDIDATE_MODEL_ID để có mô hình thứ hai.")
        return
    reviews = list(reviewed_set(store, "test"))
    if not reviews:
        st.info("Chưa có ảnh được duyệt vào tập kiểm tra.")
        return
    baseline = st.selectbox("Mô hình đối chiếu", models, key="benchmark_base")
    candidate = st.selectbox("Mô hình cần kiểm tra", [item for item in models if item != baseline], key="benchmark_candidate")
    threshold = st.slider("Ngưỡng chung (%)", 1, 99, 25, key="benchmark_threshold")
    pair = (baseline, candidate)
    if st.button("Chạy tối đa 4 lượt phân tích còn thiếu", disabled=not infer):
        jobs = [
            (item["id"], model) for item in reviews for model in pair
            if not store.get("run", run_key(item["id"], model, threshold))
        ]
        for photo_id, model in jobs[:4]:
            if not safe_run(store, photo_id, model, threshold, infer, classes):
                break
    report = benchmark(store, reviews, pair, threshold)
    st.caption(f"Ảnh có kết quả của cả hai mô hình: {report['matched']} / {report['total']}.")
    if report["matched"]:
        st.dataframe(
            pd.DataFrame([
                {
                    "Mô hình": row["model"], "Sai lệch tuyệt đối TB (con/ảnh)": row["mae"],
                    "Rệp bỏ sót": row["missed"], "Khung nhận nhầm": row["extra"],
                    "Precision":row["precision"], "Recall":row["recall"], "F1":row["f1"],
                } for row in report["models"]
            ]), hide_index=True,
        )
        st.caption("Ghép khung một-một theo độ tin cậy, với độ chồng lấn IoU từ 0,50.")
        st.download_button(
            "Tải bảng đối chiếu", json.dumps(report, ensure_ascii=False, indent=2),
            "doi_chieu_mo_hinh.json", "application/json", on_click="ignore",
        )
    with st.form("benchmark_approve"):
        reviewer = st.text_input("Người duyệt kết quả", max_chars=100)
        confirm = st.checkbox("Đã xem kết quả trên bộ ảnh kiểm tra và duyệt mô hình thử")
        approve = st.form_submit_button(
            "Lưu duyệt mô hình", disabled=report["matched"] != report["total"],
        )
    if approve:
        if confirm:
            approve_model(store, report, reviewer)
            st.success("Đã ghi duyệt. Đặt ROBOFLOW_MODEL_ID bằng mã đã duyệt khi muốn đưa vào mặc định.")
        else:
            st.error("Hãy xác nhận đã xem kết quả kiểm tra.")


def render_review(store, infer, models, settings):
    st.subheader("Rà soát ảnh AI")
    classes = settings("ROBOFLOW_APHID_CLASSES") or "aphid,rệp,rep"
    screen = st.radio("Công việc", ("Duyệt ảnh", "So sánh mô hình"), horizontal=True)
    if screen == "Duyệt ảnh":
        review_panel(store, infer, models, classes)
        st.caption("Dùng lệnh export-roboflow trong hướng dẫn để xuất các ảnh thuộc tập huấn luyện sang Roboflow.")
    else:
        benchmark_panel(store, infer, models, classes)
