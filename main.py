import argparse
import asyncio
import atexit
import os
import threading

from app import whatsapp_bridge

# Run from the project folder whatever directory Jarvis was started from:
# data/, config files and the MCP servers use paths relative to it.
os.chdir(os.path.dirname(os.path.abspath(__file__)))

atexit.register(whatsapp_bridge.stop)

DASHBOARD_PORT = 8010


async def run_server(**options):
    # Imported when used: the dashboard doesn't need it.
    from app.runtime.server import run_server as serve_runtime

    await serve_runtime(**options)


def start_runtime_server():
    print("Starting runtime WebSocket server on ws://127.0.0.1:8765")
    try:
        asyncio.run(run_server(host="127.0.0.1", port=8765))
    except OSError as exc:
        if getattr(exc, "errno", None) in {10048, 98}:
            print("\nRuntime WebSocket server already running on ws://127.0.0.1:8765; reusing the existing instance.")
            return
        raise
    except KeyboardInterrupt:
        print("\nRuntime server stopped.")


def start_http_server():
    import uvicorn

    print("Starting HTTP UI server on http://127.0.0.1:8000")
    uvicorn.run("app.server:app", host="127.0.0.1", port=8000, log_level="info")


def main():
    whatsapp_bridge.start()
    runtime_thread = threading.Thread(target=start_runtime_server, daemon=True)
    runtime_thread.start()
    try:
        start_http_server()
    except KeyboardInterrupt:
        print("\nExiting...")
    finally:
        whatsapp_bridge.stop()


def cli():
    parser = argparse.ArgumentParser(description="Jarvis")
    parser.add_argument(
        "--dashboard", action="store_true",
        help="only the website for managing JarvisMCP: no chat, agent or model",
    )
    parser.add_argument("--port", type=int, help=f"the dashboard's port (default {DASHBOARD_PORT})")
    args = parser.parse_args()
    if not args.dashboard:
        if args.port is not None:
            parser.error("--port is for --dashboard")
        main()
        return
    from app import dashboard

    try:
        dashboard.run(args.port or DASHBOARD_PORT)
    except KeyboardInterrupt:
        print("\nExiting...")


if __name__ == "__main__":
    cli()
