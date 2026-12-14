"""Hugging Face Gradio Space entrypoint running the TDS Telegram agent in the background."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import spaces  # Must be imported BEFORE gradio on Hugging Face ZeroGPU
except ImportError:
    class _DummySpaces:
        @staticmethod
        def GPU(fn=None, **_kwargs):
            return fn if fn is not None else (lambda f: f)

    spaces = _DummySpaces()  # type: ignore

import gradio as gr

from agent import run_agent

_STARTED_AT = time.time()
_AGENT_ERROR: str = ""
_AGENT_STARTED = False


def _agent_thread() -> None:
    global _AGENT_ERROR, _AGENT_STARTED
    _AGENT_STARTED = True
    try:
        asyncio.run(run_agent(start_health_server=False))
    except Exception as exc:
        _AGENT_ERROR = f"{type(exc).__name__}: {exc}"
        print(f"[app] agent thread exited: {_AGENT_ERROR}")


def _status_text() -> str:
    uptime = round(time.time() - _STARTED_AT, 1)
    if _AGENT_ERROR:
        return f"Status: ERROR ({_AGENT_ERROR}) | uptime={uptime}s"
    return f"Status: RUNNING | uptime={uptime}s | control via private Telegram logs group"


@spaces.GPU
def check_status(_unused: str = "") -> str:
    """ZeroGPU-compatible status handler."""
    return _status_text()


threading.Thread(target=_agent_thread, name="tds-agent-worker", daemon=True).start()

with gr.Blocks(title="TDS Agent") as demo:
    gr.Markdown("### TDS Autonomous Agent")
    status_box = gr.Textbox(label="Runtime Status", value=_status_text, interactive=False)
    gr.Button("Refresh").click(fn=check_status, inputs=status_box, outputs=status_box)

if __name__ == "__main__":
    print(f"[app] spaces={getattr(spaces, '__file__', 'dummy')}", flush=True)
    demo.launch()
