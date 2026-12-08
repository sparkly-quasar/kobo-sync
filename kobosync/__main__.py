"""python -m kobosync: the web app, the Kobo's endpoint and the folder watcher."""
import asyncio
import contextlib
import logging
import signal
import sys

import uvicorn

from . import config, library


class _Server(uvicorn.Server):
    """Two servers share one process, so signals are handled once, below."""
    @contextlib.contextmanager
    def capture_signals(self):
        yield


async def serve(cfg):
    servers = [
        _Server(uvicorn.Config("kobosync.app:app", host=cfg["host"], port=int(cfg["port"]),
                               log_level="warning")),
        _Server(uvicorn.Config("kobosync.kobo_api:app", host=cfg["kobo_host"],
                               port=int(cfg["kobo_port"]), log_level="warning")),
    ]
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: [setattr(s, "should_exit", True) for s in servers])
    tasks = [asyncio.create_task(s.serve()) for s in servers]
    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for s in servers:       # one stopped (or failed to start): stop the other too
        s.should_exit = True
    await asyncio.gather(*tasks, return_exceptions=True)
    for t in done:
        if t.exception():
            raise t.exception()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    cfg = config.ensure_token()
    host = str(cfg["host"]).strip()
    if host in config.PUBLIC_HOSTS:
        sys.exit("KoboSync will not put its web app on every interface. Set host to 127.0.0.1 "
                 "(with `tailscale serve`) or to one address of this machine.")
    print(f"KoboSync web app on http://{host}:{cfg['port']}  (config: {config.CONFIG_PATH})")
    print(f"Kobo endpoint on {cfg['kobo_host']}:{cfg['kobo_port']}", flush=True)
    library.watcher.start()
    asyncio.run(serve(cfg))


if __name__ == "__main__":
    main()
