import argparse
import logging
from pathlib import Path

from .runtime import Runtime
from .web import create_app


def main():
    parser = argparse.ArgumentParser(description="Система автоматического тестирования")
    parser.add_argument("--database", type=Path, default=Path("instance/testing.sqlite3"))
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="Папка с тестами pytest")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--demo", action="store_true", help="Создать демонстрационные наборы")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = create_app(args.database, args.project)
    services = app.extensions["testing_system"]
    if args.demo:
        services.catalog.seed_demo()
        services.catalog.seed_order_checks()
    with Runtime(services.scheduler, services.runner):
        app.run(host="127.0.0.1", port=args.port, use_reloader=False)


if __name__ == "__main__":
    main()
