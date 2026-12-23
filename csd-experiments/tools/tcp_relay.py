#!/usr/bin/env python3
"""Minimal TCP relay used to inject a reversible CSD endpoint interruption."""

import argparse
import select
import socket
import threading


def relay(client, target_host, target_port):
    upstream = None
    try:
        upstream = socket.create_connection((target_host, target_port), timeout=10)
        upstream.settimeout(None)
        sockets = (client, upstream)
        while True:
            readable, _, _ = select.select(sockets, (), (), 30)
            if not readable:
                continue
            for source in readable:
                destination = upstream if source is client else client
                data = source.recv(65536)
                if not data:
                    return
                destination.sendall(data)
    except (ConnectionError, OSError):
        return
    finally:
        client.close()
        if upstream is not None:
            upstream.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--listen-port", type=int, required=True)
    parser.add_argument("--target-host", default="127.0.0.1")
    parser.add_argument("--target-port", type=int, required=True)
    args = parser.parse_args()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((args.listen_host, args.listen_port))
        server.listen(64)
        print(
            f"relay listening on {args.listen_host}:{args.listen_port} "
            f"to {args.target_host}:{args.target_port}",
            flush=True,
        )
        while True:
            client, _ = server.accept()
            threading.Thread(
                target=relay,
                args=(client, args.target_host, args.target_port),
                daemon=True,
            ).start()


if __name__ == "__main__":
    main()
