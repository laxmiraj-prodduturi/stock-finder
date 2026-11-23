"""
LAN relay for the research machine: 0.0.0.0:8000 → 127.0.0.1:8001 (the app), byte for byte.

Why: macOS's application firewall ignores "Allow" rules for the app's Python (an ad-hoc signed
build from uv), so other devices on the home network can't reach the app directly. Apple's own
/usr/bin/python3 is allowed automatically as signed built-in software, so it runs this relay.
Standard library only, Python 3.8+ (the macOS system Python).
"""
import asyncio
import os

LISTEN_PORT = int(os.environ.get("RELAY_LISTEN_PORT", "8000"))
APP_PORT = int(os.environ.get("RELAY_APP_PORT", "8001"))


async def pipe(reader, writer):
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def handle(client_reader, client_writer):
    try:
        app_reader, app_writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", APP_PORT), 5)
    except Exception:
        client_writer.close()
        return
    await asyncio.gather(pipe(client_reader, app_writer), pipe(app_reader, client_writer))


async def main():
    server = await asyncio.start_server(handle, "0.0.0.0", LISTEN_PORT)
    print(f"relay 0.0.0.0:{LISTEN_PORT} -> 127.0.0.1:{APP_PORT}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
