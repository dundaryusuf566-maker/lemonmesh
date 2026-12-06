import argparse
import json
import threading
from .gateway import Node, load_nodes, make_server
from .hardware import snapshot
from .demo import make_demo


def main():
    parser = argparse.ArgumentParser(description="LemonMesh inference gateway")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="Print a read-only hardware snapshot")
    from . import configure
    init = sub.add_parser("init", help="Write a node config by asking running Lemonade servers what is loaded")
    configure.add_arguments(init)
    from . import benchmark
    bench = sub.add_parser("benchmark", help="Compare direct Lemonade and gateway streaming latency")
    benchmark.add_arguments(bench)
    from . import verifier
    verify_server = sub.add_parser("verifier", help="Run experimental native greedy verification on loopback")
    verifier.add_arguments(verify_server)
    from . import draft
    draft_parser = sub.add_parser("draft-experiment", help="Compare an independent draft against target greedy output")
    draft.add_arguments(draft_parser)
    demo = sub.add_parser("demo", help="Run two synthetic nodes and a gateway (no model required)")
    demo.add_argument("--port", type=int, default=8080)
    serve = sub.add_parser("serve", help="Route to configured Lemonade servers")
    serve.add_argument("--config", default="config.local.toml",
                       help="Node config (create one with: python -m lemonmesh init)")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument("--queue-capacity", type=int, default=8, help="Maximum waiting requests; 0 disables waiting")
    serve.add_argument("--max-connections", type=int, default=64, help="Maximum concurrent HTTP handlers (1..1024)")
    serve.add_argument("--header-timeout", type=float, default=10, help="Absolute client request-line/header deadline")
    serve.add_argument("--body-timeout", type=float, default=30, help="Absolute client body upload deadline")
    serve.add_argument("--queue-timeout", type=float, default=15, help="Maximum queue wait in seconds (0..300)")
    for name, default in (("connect", 10), ("first-token", 60), ("idle", 30), ("total", 300)):
        serve.add_argument("--" + name + "-timeout", type=float, default=default,
                           help="Upstream phase limit in seconds (queue/body upload excluded)")
    serve.add_argument("--min-free-memory-mib", type=int, default=512,
                       help="Minimum available host RAM for local nodes; 0 disables the guard")
    args = parser.parse_args()
    if args.command == "init":
        raise SystemExit(configure.run(args))
    if args.command == "draft-experiment":
        raise SystemExit(draft.run(args))
    if args.command == "verifier":
        verifier.run(args)
        return
    if args.command == "benchmark":
        raise SystemExit(benchmark.run(args))
    if args.command == "doctor":
        print(json.dumps(snapshot(), indent=2))
        return
    fixtures = []
    server = None
    try:
        if args.command == "demo":
            nodes = []
            # Two synthetic nodes with different windows show context-aware routing without a model.
            for name, window, slots in (("demo-small", 1024, 2), ("demo-large", 4096, 1)):
                fixture = make_demo(0, name, context=window, lemonade_health=True)
                fixtures.append(fixture)
                threading.Thread(target=fixture.serve_forever, daemon=True).start()
                nodes.append(Node(name, f"http://127.0.0.1:{fixture.server_port}/v1", ["demo-model"],
                                  max_inflight=slots, health_mode="lemonade"))
            print("SYNTHETIC DEMO: no model inference, no distributed performance claims.")
            server = make_server(nodes, port=args.port, min_free_memory_bytes=0)
        else:
            from .upstream import Timeouts
            try:
                nodes = load_nodes(args.config)
            except FileNotFoundError:
                raise SystemExit(f"Config {args.config} not found. Create it from your running Lemonade with:\n"
                                 f"  python -m lemonmesh init --output {args.config}")
            except (OSError, ValueError) as exc:
                raise SystemExit(f"Config {args.config} is invalid: {exc}")
            if any("REPLACE_WITH" in m for n in nodes for m in n.models):
                raise SystemExit(f"{args.config} still has placeholder model IDs; run: python -m lemonmesh init --force")
            server = make_server(nodes, args.host, args.port,
                                 timeouts=Timeouts(args.connect_timeout, args.first_token_timeout,
                                                   args.idle_timeout, args.total_timeout),
                                 queue_capacity=args.queue_capacity, queue_timeout=args.queue_timeout,
                                 max_connections=args.max_connections,
                                 header_timeout=args.header_timeout, body_timeout=args.body_timeout,
                                 min_free_memory_bytes=args.min_free_memory_mib * 1024 * 1024)
        base = f"http://{server.server_address[0]}:{server.server_port}"
        print(f"LemonMesh listening at {base}/v1  (status page: {base}/mesh)", flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if server:
            server.server_close()
        for fixture in fixtures:
            fixture.shutdown()
            fixture.server_close()


if __name__ == "__main__":
    main()
