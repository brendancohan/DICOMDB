import asyncio
import contextlib
import logging

from app.config import settings
from app.database import get_connection
from app.dicom_utils import test_dicom_echo
from app.models import get_setting, record_ae_check_result

logger = logging.getLogger("dicomdb")


async def run_active_echo_sweep(db_path: str) -> dict[str, int]:
    """Run C-ECHO across all Active modalities with an IP and port, persisting results."""
    conn = get_connection(db_path)
    try:
        calling_aet = get_setting(conn, "calling_aet", settings.calling_aet)
        rows = conn.execute(
            """
            SELECT a.id AS ae_id, a.ae_title, a.ip_address AS ae_ip, a.port,
                   m.ip_address AS mod_ip
            FROM modality_ae_titles a
            JOIN modalities m ON m.id = a.modality_id
            WHERE m.status = 'Active'
            """
        ).fetchall()
    finally:
        conn.close()

    targets: list[tuple[int, str, str, int]] = []
    for r in rows:
        eff_ip = (r["ae_ip"] or r["mod_ip"] or "").strip()
        port = r["port"]
        if eff_ip and port:
            targets.append((int(r["ae_id"]), str(r["ae_title"]), eff_ip, int(port)))

    if not targets:
        return {"ok_count": 0, "fail_count": 0}

    sem = asyncio.Semaphore(10)

    async def _check_one(target: tuple[int, str, str, int]) -> tuple[int, bool, str]:
        ae_id, called_aet, host, port = target
        async with sem:
            res = await asyncio.to_thread(
                test_dicom_echo, host, port, called_aet, calling_aet
            )
        return ae_id, bool(res.get("ok")), str(res.get("message") or "")

    results = await asyncio.gather(*[_check_one(t) for t in targets])

    ok_count = 0
    fail_count = 0
    conn = get_connection(db_path)
    try:
        for ae_id, ok, msg in results:
            record_ae_check_result(conn, ae_id, "echo", ok, msg)
            if ok:
                ok_count += 1
            else:
                fail_count += 1
    finally:
        conn.close()

    return {"ok_count": ok_count, "fail_count": fail_count}


async def echo_monitor_loop(db_path: str, stop_event: asyncio.Event) -> None:
    """Periodically run active C-ECHO sweeps when echo_schedule_minutes > 0."""
    while not stop_event.is_set():
        interval_min = 0
        try:
            conn = get_connection(db_path)
            try:
                raw = get_setting(
                    conn, "echo_schedule_minutes", str(settings.echo_schedule_minutes)
                )
                interval_min = int(raw) if str(raw).strip().isdigit() else 0
            finally:
                conn.close()
        except Exception:
            logger.exception("Failed reading echo_schedule_minutes setting")

        wait_seconds = max(60, interval_min * 60) if interval_min > 0 else 60
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop_event.wait(), timeout=wait_seconds)
        if stop_event.is_set():
            break

        if interval_min > 0:
            try:
                summary = await run_active_echo_sweep(db_path)
                logger.info(
                    "Scheduled C-ECHO sweep complete: %d OK, %d failed",
                    summary["ok_count"],
                    summary["fail_count"],
                )
            except Exception:
                logger.exception("Scheduled C-ECHO sweep failed")
