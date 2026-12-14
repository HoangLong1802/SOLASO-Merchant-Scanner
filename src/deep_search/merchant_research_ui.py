"""Streamlit Deep Search controls and Axio-compatible research export."""

import io
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

import streamlit as st
from scripts.maintenance.project_paths import ProjectPaths
from recovery import atomic_bytes
from uuid import uuid4
from community_research_ui import render_community_research
from src.community.community_leads_ui import render_community_leads
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from convert import HEADERS, SOURCE_FIELDS
from excel_format import format_export_workbook
from map_viewport import render_research_map
from enrichment_queue import EnrichmentError
from merchant_research import (
    CONTACT_FIELDS, DEFAULT_SOURCES, DIRECT_FIELDS, MODES, SOURCE_LABELS, RANK, REVIEW_ACTIONS, WORKER_LOCK, ResearchQueue,
    business_phone, configured_provider, contact_level, provider_endpoint, seed_website,
)


def excel_records(source, limit=None):
    book = load_workbook(source, read_only=True, data_only=True)
    try:
        leads = book["Leads"]
        rows = leads.values
        if tuple(next(rows)) != HEADERS:
            raise ValueError("The Leads sheet must have the original 26 Axio columns.")
        fields = SOURCE_FIELDS | {
            "Loại SĐT": "phone_type", "Link Zalo": "zalo", "Facebook": "facebook",
            "Instagram": "instagram", "LinkedIn": "linkedin", "TikTok": "tiktok",
            "YouTube": "youtube", "X (Twitter)": "x",
        }
        verification = iter(book["Verification"].values) if "Verification" in book else iter(())
        verify_headers = next(verification, ())
        for index, row in enumerate(rows):
            if limit is not None and index >= limit:
                break
            record = {fields[header]: value for header, value in zip(HEADERS, row) if header in fields}
            metadata = dict(zip(verify_headers, next(verification, ())))
            record.update({key: metadata[label] for label, key in (
                ("Place ID", "place_id"), ("CID", "cid"), ("Data ID", "data_id")
            ) if metadata.get(label)})
            if record.get("title"):
                yield record
    finally:
        book.close()


def contact_metrics(jobs, evidence):
    records = {job[0]: job[3] for job in jobs}
    metrics = Counter()
    seen = set()
    for row in evidence:
        key, field, value = row["merchant_id"], row["field"], row["value"]
        if key not in records or field not in CONTACT_FIELDS or contact_level(row) == "D":
            continue
        if field == "phone":
            value = (business_phone(value) or (value, None))[0]
        if (key, field, value) in seen:
            continue
        seen.add((key, field, value))
        existing = str(records[key].get(field) or "")
        if field == "phone":
            equivalent = {
                phone[0] for raw in existing.split(";") if (phone := business_phone(raw))
            }
        elif field == "website":
            equivalent = {seed_website(records[key]).rstrip("/").casefold()}
        else:
            equivalent = {item.strip().rstrip("/").casefold() for item in existing.split(";")}
        metrics[field] += value.rstrip("/").casefold() not in equivalent
    metrics["input_phone_merchants"] = sum(bool(str(record.get("phone") or "").strip()) for record in records.values())
    metrics["franchise"] = len({(row["merchant_id"], row["field"], row["value"]) for row in evidence
                                if row["merchant_id"] in records and row["field"] in DIRECT_FIELDS
                                and contact_level(row) in {"S", "B"} and row["role"] == "B1"
                                and "franchise" in row.get("evidence", "").casefold()})
    metrics["unique_verified"] = len(seen)
    metrics["duplicate_evidence"] = sum(
        row["merchant_id"] in records and row["field"] in CONTACT_FIELDS and contact_level(row) != "D"
        for row in evidence
    ) - len(seen)
    metrics["unverified"] = sum(row["merchant_id"] in records and contact_level(row) == "D" for row in evidence)
    metrics["partnership"] = len({
        (row["merchant_id"], row["field"], row["value"]) for row in evidence
        if row["merchant_id"] in records and contact_level(row) in {"S", "B"}
        and row["field"] in DIRECT_FIELDS and row["role"] in {"B1", "B2"}
    })
    metrics["decision_makers"] = len({
        (row["merchant_id"], row["field"], row["value"]) for row in evidence
        if row["merchant_id"] in records and contact_level(row) in {"S", "A"}
        and row["field"] in DIRECT_FIELDS and row["role"] in {"A1", "A2"}
    })
    metrics["verified_zalo"] = len({
        (row["merchant_id"], row["value"]) for row in evidence if row["merchant_id"] in records
        and row["field"] in {"zalo", "zalo_oa"} and contact_level(row) != "D"
    })
    return metrics


def research_export(jobs, evidence, build_workbook, filter_option, telemetry, coverage=()):
    level = filter_option.removeprefix("Level ") if filter_option.startswith("Level ") else None
    by_id = defaultdict(list)
    for row in evidence:
        by_id[row["merchant_id"]].append(dict(row))
    selected, records = [], []
    for job in jobs:
        key, mode, status, source, *_ = job
        accepted = [row for row in by_id[key] if contact_level(row) != "D"]
        fresh = [row for row in accepted if level is None or contact_level(row) == level]
        record = dict(source)
        withheld = defaultdict(set)
        for row in by_id[key]:
            if row.get("review_action") and contact_level(row) == "D":
                field = "zalo" if row["field"] == "zalo_oa" else row["field"]
                token = (business_phone(row["value"]) or (row["value"], None))[0] if field == "phone" else row["value"]
                withheld[field].add(str(token).rstrip("/").casefold())
        for field, rejected in withheld.items():
            kept = []
            for original in str(record.get(field) or "").split(";"):
                original = original.strip()
                token = (business_phone(original) or (original, None))[0] if field == "phone" else original
                if original and token.rstrip("/").casefold() not in rejected:
                    kept.append(original)
            record[field] = "; ".join(kept)
        if record.get("zalo") and not any(
            row["field"] in {"zalo", "zalo_oa"} and row["value"] == record["zalo"] for row in fresh
        ):
            by_id[key].append({
                "merchant_id": key, "field": "zalo", "value": record["zalo"],
                "source_type": "existing record", "evidence": "The input contains this link.",
                "purpose": "Unknown", "role": "D", "branch": "unknown", "status": "unverified",
            })
        values = defaultdict(list)
        for row in fresh:
            field = "zalo" if row["field"] == "zalo_oa" else row["field"]
            if row["value"] not in values[field]:
                values[field].append(row["value"])
        for field in ("phone", "emails", "website", "facebook", "zalo"):
            if values[field] and not record.get(field):
                record[field] = "; ".join(values[field]) if field in {"phone", "emails"} else values[field][0]
        phones = [business_phone(item) for item in str(record.get("phone") or "").split(";")]
        if phones and all(phones):
            record["phone"] = "; ".join(dict.fromkeys(phone[0] for phone in phones))
            if not record.get("phone_type"):
                record["phone_type"] = "; ".join(dict.fromkeys(phone[1] for phone in phones))
        sources = [url for url in str(record.get("_enrichment_sources") or "").split("; ") if url]
        record["_enrichment_sources"] = "; ".join(dict.fromkeys(sources + [row["source_url"] for row in fresh]))
        record["_enrichment_checked_at"] = max(
            [str(record.get("_enrichment_checked_at") or "")] + [row["verified_at"] for row in fresh]
        )
        checks = {
            "Business phone": any(phones) or bool(values["phone"]),
            "Verified Zalo": bool(values["zalo"]),
            "Official Facebook": bool(values["facebook"]),
            "Partnership contacts": any(row["role"] in {"B1", "B2"} and row["field"] in DIRECT_FIELDS
                                        and contact_level(row) in {"S", "B"} for row in fresh),
            "Verified decision-maker": any(row["role"] in {"A1", "A2"} and contact_level(row) in {"S", "A"}
                                          and row["field"] in DIRECT_FIELDS for row in fresh),
            "Completed Deep Search": status == "done" and RANK[mode] >= RANK["Deep Search"],
        }
        keep = (any(contact_level(row) == level and row["field"] in CONTACT_FIELDS for row in by_id[key])
                if level else filter_option == "All" or checks[filter_option])
        if keep:
            records.append(record)
            selected.append(job)
    filtered = [row for job in selected for row in by_id[job[0]] if level is None or contact_level(row) == level]
    workbook = load_workbook(io.BytesIO(build_workbook(records, "Merchant Deep Search", None)))
    leads = workbook["Leads"]
    unused_rows = leads.max_row - len(records) - 1
    if unused_rows > 0:
        leads.delete_rows(len(records) + 2, unused_rows)
    columns = ("merchant_id", "branch_id", "field", "value", "phone_type", "source_url", "source_type", "source_platform", "publication_date", "retrieved_at",
               "verified_at", "evidence", "purpose", "role", "branch", "identity_signals", "level", "status",
               "review_action", "reviewer", "review_provenance", "reviewed_at")

    def sheet(name, headers, rows):
        page = workbook.create_sheet(name)
        page.append(headers)
        for row in rows:
            page.append(row)
            for cell in page[page.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"

    job_status = {job[0]: job[2] for job in selected}
    columns += ("research_status",)
    for row in filtered:
        row["level"] = contact_level(row)
        row["research_status"] = job_status[row["merchant_id"]]
    sheet("Research_Evidence", columns, ([row.get(column) for column in columns] for row in filtered))
    sheet("Business_Contacts", columns, (
        [row.get(column) for column in columns] for row in filtered if row["field"] in CONTACT_FIELDS and contact_level(row) != "D"
    ))
    sheet("Decision_Maker_Contacts", columns, (
        [row.get(column) for column in columns] for row in filtered if row["field"] in DIRECT_FIELDS
        and contact_level(row) in {"S", "A", "B"}
    ))
    sheet("Business_Activity", columns, (
        [row.get(column) for column in columns] for row in filtered
        if row["field"] not in CONTACT_FIELDS and row.get("status") in {"source-stated", "verified"}
    ))
    coverage_columns = ("merchant_id", "url", "platform", "status", "details", "updated", "attempts")
    sheet("Source_Coverage", coverage_columns, (
        [row.get(column) for column in coverage_columns]
        for row in coverage if row["merchant_id"] in job_status
    ))
    sheet("Research_Summary", ("merchant_id", "merchant", "mode", "status", "seconds", "failures", "blocked"),
          ((key, record["title"], mode, status, seconds, failures, blocked)
           for key, mode, status, record, seconds, failures, blocked in selected))
    metrics = contact_metrics(selected, filtered)
    completeness = [(f"{field} records before", sum(bool(job[3].get(field)) for job in selected))
                    for field in ("phone", "emails", "website", "facebook", "zalo")]
    completeness.extend((f"{field} records after", sum(bool(record.get(field)) for record in records))
                        for field in ("phone", "emails", "website", "facebook", "zalo"))
    sheet("Benchmark", ("Metric", "Value"), [
        ("Selected merchants", len(selected)), ("Evidence rows", len(filtered)),
        ("Job seconds", sum(job[4] for job in selected)),
        ("Source failures", sum(job[5] for job in selected)), ("Blocked sources", sum(job[6] for job in selected)),
        ("Benchmark context", telemetry.get("benchmark_kind", "Research queue")),
        ("Measured wall time seconds", telemetry.get("wall_time")),
        ("Latest worker CPU percent", telemetry.get("cpu")),
        ("Worker peak RSS bytes", telemetry.get("peak_ram")), *completeness, *sorted(metrics.items()),
    ])
    stream = io.BytesIO()
    format_export_workbook(workbook)
    workbook.save(stream)
    return stream.getvalue()


def _worker(queue, stop, progress):
    try:
        queue.run(stop, progress)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        progress["error"] = str(exc)


def _render_bd_review(queue, jobs, evidence):
    if not evidence:
        return
    names = {job[0]: job[3]["title"] for job in jobs}
    contacts = {}
    for row in evidence:
        if row["field"] in DIRECT_FIELDS | {"zalo", "zalo_oa"}:
            key = row["merchant_id"], row["field"], row["value"]
            if key not in contacts or contact_level(contacts[key]) > contact_level(row):
                contacts[key] = row
    if not contacts:
        return
    with st.expander("Xác minh liên hệ kinh doanh"):
        merchants = list(dict.fromkeys(key[0] for key in contacts))
        merchant = st.selectbox("Doanh nghiệp cần kiểm tra", merchants,
                                format_func=lambda key: names.get(key, key), key="bd_review_merchant")
        candidates = [key for key in contacts if key[0] == merchant]
        key = st.selectbox("Liên hệ kinh doanh công khai", candidates,
                           format_func=lambda item: f"{item[1]} · {item[2]}",
                           key=f"bd_review_contact_{merchant}")
        row = contacts[key]
        st.caption(f"{contact_level(row)} · {row['source_type']} · {row['branch']}")
        st.write(row["evidence"])
        if url := row.get("source_url"):
            st.link_button("Mở nguồn bằng chứng", url)
        if action := row.get("review_action"):
            st.caption(f"{action} · {row.get('reviewer')} · {row.get('reviewed_at')}")
        actions = tuple(action for action, role in REVIEW_ACTIONS.items() if not role or (
            row["field"] in DIRECT_FIELDS and (row["field"] == "phone" or role != "C1")))
        with st.form("bd_review_form"):
            st.caption("Chỉ xác nhận khi doanh nghiệp hoặc đội kinh doanh đã kiểm tra thẩm quyền của liên hệ.")
            action = st.selectbox("Kết quả xác minh", actions, index=None)
            reviewer = st.text_input("Người xác minh")
            provenance = st.text_area("Nguồn xác nhận hoặc lý do")
            if st.form_submit_button("Lưu xác minh"):
                try:
                    queue.review_contact(*key, action, reviewer, provenance)
                    st.success("Đã lưu xác minh.")
                except (ValueError, sqlite3.Error) as exc:
                    st.error(str(exc))


@st.cache_data(ttl=30, show_spinner=False)
def _local_provider_connected(endpoint):
    parts = urlsplit(endpoint)
    if parts.netloc != "127.0.0.1:8080" or parts.scheme != "http":
        return None
    try:
        with urlopen("http://127.0.0.1:8080/healthz", timeout=2) as response:
            return response.status == 200 and response.read(16).strip() == b"OK"
    except OSError:
        return False


@st.fragment(run_every=3)
def render_deep_search(database, scan, latest_loader, build_workbook, master=None):
    state = st.session_state.setdefault("deep_research_worker", {})
    thread = state.get("thread")
    running = bool(thread and thread.is_alive())
    if st.session_state.get("merchant_tabs") not in {None, "Deep Search"} and not (running or state.get("requested")):
        return
    queue = ResearchQueue(database, master)
    quick = st.session_state.get("enrichment_worker", {}).get("thread")
    conflicts = (quick and quick.is_alive()) or WORKER_LOCK.locked()
    counts, totals, logs = queue.dashboard()
    requested = state.get("requested", False)
    has_work = bool(counts.get("pending") or counts.get("running"))
    if thread and not running:
        state.pop("thread", None)
        requested = state["requested"] = False
    path = Path(database)
    wal = path.with_name(path.name + "-wal")
    try:
        wal_stamp = wal.stat().st_mtime_ns
    except FileNotFoundError:
        wal_stamp = None
    stamp = (str(path), path.stat().st_mtime_ns, wal_stamp)
    view = st.session_state.get("deep_research_view")
    if not view or view[0] != stamp:
        view = (stamp, queue.jobs(), queue.evidence())
        st.session_state["deep_research_view"] = view
    _, jobs, evidence = view
    metrics = contact_metrics(jobs, evidence)
    endpoint = configured_provider()
    if not endpoint:
        st.warning("Chưa cấu hình SOLASO_SEARXNG_URL. Deep Search chỉ có thể tra cứu qua URL đã biết.")
    else:
        try:
            endpoint = provider_endpoint(endpoint)
        except (ValueError, EnrichmentError) as exc:
            st.warning(f"Cấu hình SearXNG không hợp lệ. Tìm nguồn mới không khả dụng. {exc}")
        else:
            connected = _local_provider_connected(endpoint)
            if connected is not None:
                st.caption(f"SearXNG · {'Đã kết nối' if connected else 'Mất kết nối'}")
            if st.button("Kiểm tra SearXNG", disabled=bool(running or conflicts)):
                try:
                    state.update(queue.provider_health(endpoint))
                except (OSError, ValueError, EnrichmentError) as exc:
                    state["provider_status"] = f"Không thể tìm nguồn mới qua SearXNG. {exc}"
                else:
                    state["provider_status"] = "SearXNG đã phản hồi JSON hợp lệ."
            st.caption(state.get("provider_status") or "SearXNG đã cấu hình, chưa kiểm tra truy vấn.")
            with st.expander("Sức khỏe công cụ tìm kiếm"):
                engines_health = queue.engine_health(endpoint)
                now = time.time()
                if engines_health:
                    st.dataframe([
                        {
                            "Công cụ": row["engine"],
                            "Trạng thái": ("Đang chờ" if row["retry_at"] > now else "Chờ kiểm tra lại"
                                           if row["reason"] else "Khả dụng" if row["ok"] else "Chưa kiểm tra"),
                            "Thành công": row["ok"],
                            "Thất bại": row["failed"],
                            "Độ trễ gần nhất (ms)": round(row["latency"] * 1000),
                            "URL ứng viên phù hợp": row["useful"],
                            "Lượt dùng cache": row["hits"],
                            "Còn chờ (giây)": max(0, int(row["retry_at"] - now)),
                            "Chi tiết": row["reason"],
                        } for row in engines_health
                    ], hide_index=True, alt="Trạng thái, thời gian chờ và thống kê từng công cụ SearXNG")
                else:
                    st.caption("Chọn Kiểm tra SearXNG để nhận diện và kiểm tra từng công cụ web.")
            if engines := state.get("provider_engines"):
                st.caption("Công cụ đã trả kết quả · " + ", ".join(engines))
            if issues := state.get("provider_issues"):
                st.warning("Công cụ bị lỗi hoặc không khả dụng · " + "; ".join(issues))
            hits, misses = state.get("provider_cache_hits", 0), state.get("provider_cache_misses", 0)
            provider = st.columns(4)
            provider[0].metric("Truy vấn hoàn tất", state.get("provider_completed", 0))
            provider[1].metric("URL ứng viên mới", len(state.get("provider_discovered", ())))
            provider[2].metric("Tỷ lệ cache tìm kiếm", f"{hits / (hits + misses):.0%}" if hits + misses else "—")
            provider[3].metric("Lỗi tìm kiếm", state.get("provider_failures", 0))
    source_labels = {"Latest scan": "Lượt quét mới nhất", "Existing merchant database": "Kho doanh nghiệp",
                     "Axio Excel": "Tệp Axio Excel"}
    source = st.selectbox("Nguồn doanh nghiệp", tuple(source_labels), format_func=source_labels.__getitem__,
                          index=1 if master is not None else 0)
    upload = st.file_uploader("Tệp Axio", type="xlsx") if source == "Axio Excel" else None
    quantity = st.text_input("Số doanh nghiệp", "10").strip()
    try:
        requested_count = int(quantity)
    except ValueError:
        requested_count = 0
    valid_quantity = quantity.isdecimal() and requested_count > 0
    mode = st.selectbox("Chế độ nghiên cứu", tuple(MODES), index=1, format_func={"Quick Search": "Cơ bản", "Deep Search": "Chuyên sâu", "Maximum Research": "Mở rộng"}.__getitem__)
    selection_labels = {"unresearched": "Chưa nghiên cứu", "missing": "Thiếu liên hệ", "all": "Tất cả",
                        "needs BD follow-up": "Cần đội kinh doanh kiểm tra"}
    selection = st.selectbox("Chọn doanh nghiệp", tuple(selection_labels), format_func=selection_labels.__getitem__)
    sources = st.multiselect("Nguồn nghiên cứu", list(SOURCE_LABELS),
                             default=[key for key in SOURCE_LABELS if key in DEFAULT_SOURCES],
                             format_func=SOURCE_LABELS.__getitem__)
    buttons = st.columns(4)
    start = buttons[0].button("Bắt đầu", disabled=bool(conflicts or requested or running or not valid_quantity or not sources
                                                     or (source == "Axio Excel" and not upload)))
    resume = buttons[1].button("Tiếp tục", disabled=bool(conflicts or requested or running or not (
        counts.get("pending") or counts.get("running") or counts.get("failed") or counts.get("unavailable")
    )))
    if buttons[2].button("Tạm dừng", disabled=not (running or requested)):
        requested = state["requested"] = False
        state["pause_requested"] = True
    if buttons[3].button("Dừng", disabled=not (running or requested)):
        requested = state["requested"] = False
        if stop := state.get("stop"):
            stop.set()
    if start or resume:
        try:
            if start:
                if source == "Axio Excel":
                    records = excel_records(io.BytesIO(upload.getvalue()))
                elif source == "Existing merchant database":
                    records = queue.existing_merchants()
                else:
                    records = (scan or {}).get("unique_records") or latest_loader()
                if master is not None and source != "Existing merchant database":
                    records = master.link_records(records)
                added = queue.enqueue(records, requested_count, mode, selection, sources=sources)
                st.caption(f"{added} doanh nghiệp đã thêm.")
            if resume and not has_work:
                queue.retry_failed()
            state.clear()
            state["requested"] = True
            st.rerun(scope="app")
        except (OSError, sqlite3.Error, ValueError, InvalidFileException, KeyError, StopIteration) as exc:
            st.error(f"Không thể khởi chạy Deep Search. {exc}")
    if requested and not running and not conflicts:
        stop = threading.Event()
        state.update(stop=stop, started=time.monotonic())
        worker = threading.Thread(target=_worker, args=(queue, stop, state), daemon=True)
        state["thread"] = worker
        try:
            worker.start()
        except RuntimeError as exc:
            state.update(requested=False, error=str(exc))
    if state.get("wait_reason"):
        st.warning(state["wait_reason"])
    if state.get("stop") and state["stop"].is_set():
        st.caption("Đã gửi yêu cầu dừng Deep Search. Công việc chưa xong được giữ trong hàng đợi.")
    progress = st.columns(6)
    progress[0].metric("Đã hoàn tất", counts.get("done", 0))
    progress[1].metric("Đang chờ", counts.get("pending", 0))
    progress[2].metric("Số điện thoại kinh doanh mới", metrics["phone"])
    progress[3].metric("Liên hệ người quyết định đã xác minh", metrics["decision_makers"])
    progress[4].metric("Lỗi nguồn / bị chặn", f"{totals[1]} / {totals[2]}")
    progress[5].metric("Đang nghiên cứu", counts.get("running", 0))
    partnership, zalo, unverified = st.columns(3)
    partnership.metric("Liên hệ hợp tác", metrics["partnership"])
    zalo.metric("Zalo đã xác minh", metrics["verified_zalo"])
    unverified.metric("Liên hệ chưa xác minh", len({
        (row["merchant_id"], row["field"], row["value"]) for row in evidence
        if row["field"] in DIRECT_FIELDS | {"zalo", "zalo_oa"} and contact_level(row) == "D"
    }))
    if state.get("pause_requested"):
        st.caption("Tạm dừng sau doanh nghiệp hiện tại. Hàng đợi còn lại được lưu trong SQLite.")
    st.write(f"Nguồn hiện tại · {state.get('merchant') or '—'} · {state.get('source') or '—'}")
    eta = totals[0] / counts["done"] * counts.get("pending", 0) if counts.get("done") else None
    elapsed = time.monotonic() - state["started"] if running else totals[0]
    st.caption(f"Thời gian {elapsed:.1f}s · Còn khoảng {f'{eta:.0f}s' if eta is not None else '—'} · "
               f"CPU hệ thống {state.get('system_cpu', 0):.1f}% · "
               f"RAM khả dụng {state.get('available_ram', 0)/1024**3:.1f} GiB · "
               f"RSS đỉnh của ứng dụng {state.get('peak_ram', 0)/1048576:.1f} MiB · "
               f"Ghi SQLite {state.get('write_seconds', 0):.2f}s · Worker {int(running)}")
    hits, misses = state.get("cache_hits", 0), state.get("cache_misses", 0)
    st.caption(f"Doanh nghiệp còn lại {counts.get('pending', 0) + counts.get('running', 0)} · "
               f"Lượt dùng bộ nhớ đệm {hits}/{hits + misses}")
    if counts.get("unavailable") or counts.get("failed"):
        st.caption(f"Thiếu nguồn cho {counts.get('unavailable', 0)} doanh nghiệp · "
                   f"Số lỗi {counts.get('failed', 0)}")
    if state.get("error"):
        st.error(state["error"])
    if logs:
        st.code("\n".join(f"{datetime.fromtimestamp(at):%H:%M:%S} {line}" for at, line in logs), language=None)
    with st.expander("Kết quả và nguồn theo doanh nghiệp"):
        if jobs:
            names = {key: record["title"] for key, _, _, record, *_ in jobs}
            merchant = st.selectbox("Doanh nghiệp", list(names), format_func=names.__getitem__,
                                    key="research_source_coverage_merchant")
            source_rows = queue.source_coverage(merchant)
            merchant_evidence = [row for row in evidence if row["merchant_id"] == merchant]
            attempted = sum(row["attempts"] > 0 for row in source_rows)
            retrieved = sum(row["status"] in {"evidence", "unverified"} for row in source_rows)
            st.caption(f"URL đã ghi nhận {len(source_rows)} · Đã thử tải {attempted} · "
                       f"Đã đọc hoặc dùng cache {retrieved} · "
                       f"Liên hệ đủ điều kiện {sum(row['field'] in DIRECT_FIELDS and contact_level(row) != 'D' for row in merchant_evidence)} · "
                       f"Còn thiếu bằng chứng {sum(row['status'] != 'evidence' for row in source_rows)}")
            if source_rows:
                states = {"discovered": "Đã tìm thấy", "evidence": "Có dữ liệu", "unverified": "Thiếu bằng chứng",
                          "paused": "Đang chờ nguồn", "blocked": "Bị chặn", "failed": "Lỗi tải"}
                st.dataframe([{"URL": row["url"], "Nguồn": SOURCE_LABELS.get(row["platform"], row["platform"]),
                               "Trạng thái": states[row["status"]], "Chi tiết": row["details"]}
                              for row in source_rows], hide_index=True, alt="Các URL và trạng thái đọc nguồn")
            if merchant_evidence:
                st.dataframe([{"Dữ liệu": row["field"], "Giá trị": row["value"], "Bằng chứng": row["evidence"],
                               "Trạng thái": row["status"], "Vai trò": row["role"], "URL": row["source_url"]}
                              for row in merchant_evidence], hide_index=True, alt="Bằng chứng công khai và trạng thái xác minh")
        else:
            st.caption("Chưa có doanh nghiệp trong hàng đợi.")
    st.caption(f"Hồ sơ đầu vào có số {metrics['input_phone_merchants']} · "
               f"Liên hệ có bằng chứng {metrics['unique_verified']} · "
               f"Bằng chứng lặp {metrics['duplicate_evidence']} · Chưa xác minh {metrics['unverified']}")
    _render_bd_review(queue, jobs, evidence)
    render_community_leads(database, master, build_workbook)
    render_community_research(database, master, build_workbook)
    export_labels = {
        "All": "Tất cả", "Business phone": "Điện thoại kinh doanh", "Verified Zalo": "Zalo đã xác minh",
        "Official Facebook": "Facebook chính thức", "Partnership contacts": "Liên hệ hợp tác",
        "Verified decision-maker": "Người quyết định đã xác minh", "Completed Deep Search": "Đã nghiên cứu",
        **{f"Level {level}": f"Mức {level}" for level in "SABCD"},
    }
    filter_option = st.selectbox("Lọc dữ liệu xuất", tuple(export_labels), format_func=export_labels.__getitem__)
    if jobs and st.button("Chuẩn bị tệp nghiên cứu"):
        try:
            data = research_export(jobs, evidence, build_workbook, filter_option, state, queue.source_coverage())
            paths = ProjectPaths()
            if paths.configuration():
                folder = paths.directory("exports") / "deep_search"
                folder.mkdir(parents=True, exist_ok=True)
                atomic_bytes(folder / f"{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:8]}_Deep_Search.xlsx", data)
            st.session_state["deep_export"] = data
        except (OSError, ValueError, KeyError) as exc:
            st.error(f"Không thể tạo tệp nghiên cứu. {exc}")
    if st.session_state.get("deep_export"):
        st.download_button("Tải tệp nghiên cứu", st.session_state["deep_export"],
                           "Merchant_Deep_Search.xlsx", on_click="ignore")
    if st.session_state.get("merchant_tabs") == "Deep Search":
        render_research_map(job[3] for job in jobs if job[2] == "done")
