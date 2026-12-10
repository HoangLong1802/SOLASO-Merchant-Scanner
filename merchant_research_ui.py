"""Streamlit Deep Search controls and Axio-compatible research export."""

import io
import os
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime

import streamlit as st
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from convert import HEADERS, SOURCE_FIELDS
from enrichment_queue import _normalize_phone
from merchant_research import (
    CONTACT_FIELDS, MODES, RANK, WORKER_LOCK, ResearchQueue, scanner_busy, seed_website,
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
        if key not in records or field not in CONTACT_FIELDS or row["status"] != "verified":
            continue
        if (key, field, value) in seen:
            continue
        seen.add((key, field, value))
        existing = str(records[key].get(field) or "")
        if field == "phone":
            equivalent = {
                phone[0] for raw in existing.split(";") if (phone := _normalize_phone(raw))
            }
        elif field == "website":
            equivalent = {seed_website(records[key]).rstrip("/").casefold()}
        else:
            equivalent = {item.strip().rstrip("/").casefold() for item in existing.split(";")}
        metrics[field] += value.rstrip("/").casefold() not in equivalent
    metrics["partnership"] = len({
        (row["merchant_id"], row["field"], row["value"]) for row in evidence
        if row["merchant_id"] in records and row["status"] == "verified"
        and row["field"] in {"phone", "emails"} and row["role"] == "B1"
    })
    metrics["decision_makers"] = len({
        (row["merchant_id"], row["field"], row["value"]) for row in evidence
        if row["merchant_id"] in records and row["status"] == "verified"
        and row["field"] in {"phone", "emails"} and row["role"] in {"A1", "A2"}
        and row["branch"] == "branch"
    })
    return metrics


def research_export(jobs, evidence, build_workbook, filter_option, telemetry):
    by_id = defaultdict(list)
    for row in evidence:
        by_id[row["merchant_id"]].append(row)
    selected, records = [], []
    for job in jobs:
        key, mode, status, source, *_ = job
        fresh = [row for row in by_id[key] if row["status"] == "verified"]
        record = dict(source)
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
        phones = [_normalize_phone(item) for item in str(record.get("phone") or "").split(";")]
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
            "Partnership contacts": any(row["role"] == "B1" and row["field"] in {"phone", "emails"} for row in fresh),
            "Verified decision-maker": any(row["role"] in {"A1", "A2"} and row["branch"] == "branch"
                                          and row["field"] in {"phone", "emails"} for row in fresh),
            "Completed Deep Search": status == "done" and RANK[mode] >= RANK["Deep Search"],
        }
        if filter_option == "All" or checks[filter_option]:
            records.append(record)
            selected.append(job)
    filtered = [row for job in selected for row in by_id[job[0]]]
    workbook = load_workbook(io.BytesIO(build_workbook(records, "Merchant Deep Search", None)))
    leads = workbook["Leads"]
    unused_rows = leads.max_row - len(records) - 1
    if unused_rows > 0:
        leads.delete_rows(len(records) + 2, unused_rows)
    columns = ("merchant_id", "field", "value", "source_url", "source_type", "publication_date",
               "verified_at", "evidence", "purpose", "role", "branch", "status")

    def sheet(name, headers, rows):
        page = workbook.create_sheet(name)
        page.append(headers)
        for row in rows:
            page.append(row)
            for cell in page[page.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        page.freeze_panes = "A2"
        page.auto_filter.ref = page.dimensions

    sheet("Research_Evidence", columns, ([row.get(column) for column in columns] for row in filtered))
    sheet("Business_Contacts", columns, (
        [row.get(column) for column in columns] for row in filtered if row["field"] in CONTACT_FIELDS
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
    workbook.save(stream)
    return stream.getvalue()


def _worker(queue, stop, progress):
    try:
        queue.run(stop, progress)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        progress["error"] = str(exc)


@st.fragment(run_every=2)
def render_deep_search(database, scan, latest_loader, build_workbook):
    queue = ResearchQueue(database)
    state = st.session_state.setdefault("deep_research_worker", {})
    thread = state.get("thread")
    running = bool(thread and thread.is_alive())
    scan_running = bool(scan and scan.get("status") == "running") or scanner_busy()
    quick = st.session_state.get("enrichment_worker", {}).get("thread")
    conflicts = scan_running or (quick and quick.is_alive()) or WORKER_LOCK.locked()
    counts, totals, logs = queue.dashboard()
    jobs, evidence = queue.jobs(), queue.evidence()
    metrics = contact_metrics(jobs, evidence)
    if not os.environ.get("SOLASO_SEARXNG_URL"):
        st.caption("Website lookup uses existing URLs. Configure SOLASO_SEARXNG_URL for new-source discovery.")
    source = st.selectbox("Merchant source", ("Latest scan", "Existing merchant database", "Axio Excel"))
    upload = st.file_uploader("Axio workbook", type="xlsx") if source == "Axio Excel" else None
    quantity = st.text_input("Merchant quantity", "10").strip()
    try:
        requested_count = int(quantity)
    except ValueError:
        requested_count = 0
    valid_quantity = quantity.isdecimal() and requested_count > 0
    mode = st.selectbox("Research mode", tuple(MODES), index=1)
    selection = st.selectbox("Merchant selection", ("unresearched", "missing", "all"))
    buttons = st.columns(3)
    start = buttons[0].button("Start", disabled=bool(conflicts or running or not valid_quantity
                                                     or (source == "Axio Excel" and not upload)))
    resume = buttons[1].button("Resume", disabled=bool(conflicts or running or not (
        counts.get("pending") or counts.get("running") or counts.get("failed") or counts.get("unavailable")
    )))
    if buttons[2].button("Stop", disabled=not running):
        state["stop"].set()
    if scan_running:
        st.info("Deep Search waits while Gosom is running.")
    if start or resume:
        try:
            if start:
                if source == "Axio Excel":
                    records = excel_records(io.BytesIO(upload.getvalue()))
                elif source == "Existing merchant database":
                    records = queue.existing_merchants()
                else:
                    records = (scan or {}).get("unique_records") or latest_loader()
                added = queue.enqueue(records, requested_count, mode, selection)
                st.caption(f"{added} merchants added.")
            if resume:
                queue.retry_failed()
            stop = threading.Event()
            state.clear()
            state.update(stop=stop, started=time.monotonic())
            state["thread"] = threading.Thread(target=_worker, args=(queue, stop, state), daemon=True)
            state["thread"].start()
            st.rerun(scope="app")
        except (OSError, sqlite3.Error, ValueError, InvalidFileException, KeyError, StopIteration) as exc:
            st.error(f"Could not start Deep Search: {exc}")
    progress = st.columns(5)
    progress[0].metric("Completed", counts.get("done", 0))
    progress[1].metric("Pending", counts.get("pending", 0))
    progress[2].metric("New contacts", sum(metrics[field] for field in CONTACT_FIELDS))
    progress[3].metric("Verified decision-maker contacts", metrics["decision_makers"])
    progress[4].metric("Source failures / blocked", f"{totals[1]} / {totals[2]}")
    st.write(f"{state.get('merchant') or '—'} · {state.get('source') or '—'}")
    eta = totals[0] / counts["done"] * counts.get("pending", 0) if counts.get("done") else None
    elapsed = time.monotonic() - state["started"] if running else totals[0]
    st.caption(f"Elapsed {elapsed:.1f}s · ETA {f'{eta:.0f}s' if eta is not None else '—'} · "
               f"CPU {state.get('cpu', 0):.1f}% · peak RSS {state.get('peak_ram', 0)/1048576:.1f} MB")
    if counts.get("unavailable") or counts.get("failed"):
        st.caption(f"Unavailable sources for {counts.get('unavailable', 0)} merchants · "
                   f"Failed jobs {counts.get('failed', 0)}")
    if state.get("error"):
        st.error(state["error"])
    if logs:
        st.code("\n".join(f"{datetime.fromtimestamp(at):%H:%M:%S} {line}" for at, line in logs), language=None)
    filter_option = st.selectbox("Research export filter", (
        "All", "Business phone", "Verified Zalo", "Official Facebook", "Partnership contacts",
        "Verified decision-maker", "Completed Deep Search",
    ))
    if jobs and st.button("Prepare research workbook"):
        try:
            st.session_state["deep_export"] = research_export(jobs, evidence, build_workbook, filter_option, state)
        except (OSError, ValueError, KeyError) as exc:
            st.error(f"Could not prepare research workbook: {exc}")
    if st.session_state.get("deep_export"):
        st.download_button("Download research workbook", st.session_state["deep_export"],
                           "Merchant_Deep_Search.xlsx", on_click="ignore")
