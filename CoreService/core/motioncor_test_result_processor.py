"""
Result processor for single-file test tasks (Run Processing Jobs page).

Listens to the MotionCor and CTF test output queues and broadcasts each
result to the WebSocket clients waiting on that task. Nothing is stored in
the database: the outputs stay in the task's scratch folder under /jobs, except
the run log, which is kept in the home folder.
"""
import asyncio
import json
import logging
import os
import threading
from datetime import datetime
from typing import Optional

from config import MAGELLON_HOME_DIR, app_settings
from core.run_log import read_run_log_command
from magellon_sdk.bus.binders.rmq._client import RabbitmqClient
from services.motioncor_test_service import broadcast_to_task_connections
from services.task_output_processor import _move_file_to_directory

logger = logging.getLogger(__name__)

RUN_LOGS = {"motioncorRunLog": ("fao", "_motioncor.log"), "ctfRunLog": ("ctf", "_ctffind.log")}
TEST_SESSION_DIR = "testing"

# The web server's event loop; the WebSockets belong to it, so results are
# sent from there (set by result_consumer_engine at startup).
_web_loop = None


def _broadcast(task_id, message) -> None:
    coro = broadcast_to_task_connections(task_id, message)
    if _web_loop is not None and _web_loop.is_running():
        asyncio.run_coroutine_threadsafe(coro, _web_loop).result(timeout=30)
    else:
        asyncio.run(coro)


def _keep_run_logs(output_files: list) -> Optional[str]:
    """Move each run log to <home>/testing/<fao or ctf>/<image>/, laid out as
    an import's logs are, since the task's scratch folder is cleaned nightly.
    Always under "testing", so a test never lands in a real session's results.
    Returns the command recorded in the log, for the page to show."""
    command = None
    for output_file in output_files:
        kind = RUN_LOGS.get(output_file.get("name")) if isinstance(output_file, dict) else None
        path = output_file.get("path") if kind else None
        if not path:
            continue
        sub_dir, suffix = kind
        name = os.path.basename(path)
        folder = os.path.join(MAGELLON_HOME_DIR, TEST_SESSION_DIR, sub_dir, name.removesuffix(suffix))
        if _move_file_to_directory(path, folder):
            output_file["path"] = os.path.join(folder, name)
        command = read_run_log_command(output_file["path"])
    return command


def _ctf_values(result: dict) -> Optional[dict]:
    """A CTF test's values as the CTF tab shows them (None for MotionCor)."""
    from services.ctf_summary import ctf_summary
    for item in result.get("meta_data") or []:
        if isinstance(item, dict) and item.get("key") == "CTF":
            try:
                value = item.get("value")
                return ctf_summary(json.loads(value) if isinstance(value, str) else value)
            except (ValueError, TypeError):
                return None
    return None


def process_result_message(ch, method, properties, body):
    """Keep the result's run log, broadcast the result to the task's WebSocket
    clients, then ack."""
    try:
        result_dict = json.loads(body.decode("utf-8"))
        # TaskResultMessage carries task_id; fall back to id.
        task_id = str(result_dict.get("task_id") or result_dict.get("id"))
        output_files = result_dict.get("output_files") or []
        logger.info("Test result for task %s: %d output file(s)", task_id, len(output_files))
        result_dict["run_command"] = _keep_run_logs(output_files)
        result_dict["ctf"] = _ctf_values(result_dict)
        _broadcast(task_id, {
            "type": "result",
            "task_id": task_id,
            "status": "completed" if (result_dict.get("code") or 200) < 400 else "failed",
            "data": result_dict,
            "timestamp": datetime.now().isoformat(),
        })
        ch.basic_ack(delivery_tag=method.delivery_tag)
    except json.JSONDecodeError as e:
        logger.error(f"Error decoding JSON result: {e}")
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
    except Exception as e:
        logger.error(f"Error processing test result message: {e}")
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)


def _consume(queue_name: str) -> None:
    rabbitmq_client = RabbitmqClient(app_settings.rabbitmq_settings)
    try:
        rabbitmq_client.connect()
        rabbitmq_client.declare_queue(queue_name)
        rabbitmq_client.consume(queue_name, process_result_message)
        logger.info(f"Test result processor consuming {queue_name}")
        rabbitmq_client.start_consuming()
    except Exception as e:
        logger.error(f"Test result processor for {queue_name} stopped: {e}")
    finally:
        rabbitmq_client.close_connection()


def result_consumer_engine(web_loop=None):
    """Consume the MotionCor and CTF test output queues (one thread each)."""
    global _web_loop
    _web_loop = web_loop
    settings = app_settings.rabbitmq_settings
    queues = [getattr(settings, "MOTIONCOR_TEST_OUT_QUEUE_NAME", None) or "motioncor_test_outqueue",
              getattr(settings, "CTF_TEST_OUT_QUEUE_NAME", None) or "ctf_test_outqueue"]
    threads = [threading.Thread(target=_consume, args=(q,), name=f"test-results-{q}", daemon=True)
               for q in queues]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
