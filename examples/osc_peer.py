"""Listen to Avatar Voice on localhost and optionally send one observed gesture."""
import argparse
from time import monotonic

from pythonosc.dispatcher import Dispatcher
from pythonosc.osc_server import BlockingOSCUDPServer
from pythonosc.udp_client import SimpleUDPClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gesture", help="在语音插件已连接时发送一次，例如：举手")
    parser.add_argument("--seconds", type=float, default=30, help="监听秒数，默认 30")
    args = parser.parse_args()
    dispatcher = Dispatcher()

    def report(address, value):
        print(f"{monotonic():.3f} {address} {value}", flush=True)

    for name in ("speaking", "takeover", "input_active", "context_sent"):
        dispatcher.map("/voice/" + name, report)
    with BlockingOSCUDPServer(("127.0.0.1", 9021), dispatcher) as server:
        server.timeout = .1
        if args.gesture:
            client = SimpleUDPClient("127.0.0.1", 9020)
            try:
                client.send_message("/avatar/context", args.gesture)
                print("sent /avatar/context", args.gesture, flush=True)
            finally:
                client.close()
        stop_at = monotonic() + args.seconds
        while monotonic() < stop_at:
            server.handle_request()


if __name__ == "__main__":
    main()
