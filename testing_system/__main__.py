import argparse
import logging
from hashlib import sha256
from os.path import normcase
from pathlib import Path

from .runtime import Runtime
from .web import create_app


def default_database(project_root: Path) -> Path:
    if project_root == Path.cwd().resolve():
        return Path("instance/testing.sqlite3")
    project_key = sha256(normcase(str(project_root)).encode("utf-8")).hexdigest()[:16]
    return Path("instance") / f"testing-{project_key}.sqlite3"


def main():
    parser = argparse.ArgumentParser(description="Система автоматического тестирования")
    parser.add_argument("--database", type=Path, help="Путь к SQLite. По умолчанию отдельная база для проекта.")
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="Папка с тестами pytest")
    parser.add_argument("--python", type=Path, help="Путь к интерпретатору Python проекта для запуска pytest")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--demo", action="store_true", help="Создать демонстрационные наборы")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    project_root = args.project.resolve()
    database_path = args.database if args.database is not None else default_database(project_root)
    try:
        app = create_app(database_path, project_root, python=args.python)
    except ValueError as error:
        parser.error(str(error))
    services = app.extensions["testing_system"]
    if args.demo:
        services.catalog.seed_demo()
        services.catalog.seed_order_checks()
    with Runtime(services.scheduler, services.runner):
        app.run(host="127.0.0.1", port=args.port, use_reloader=False)


if __name__ == "__main__":
    main()
