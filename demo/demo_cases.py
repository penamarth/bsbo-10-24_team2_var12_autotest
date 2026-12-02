import sqlite3
from contextlib import closing

import pytest


def checkout_total(subtotal):
    """Демонстрационный расчёт заказа. Скидка 10% действует от 5 000 ₽."""
    # Дефект на границе нужен для демонстрации статуса FAILED.
    return subtotal * 90 // 100 if subtotal > 5_000 else subtotal


@pytest.fixture
def orders_db(tmp_path):
    path = tmp_path / "orders.sqlite3"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, total INTEGER)")
    return path


def test_passes(orders_db):
    """Заказ выше порога сохраняется со скидкой."""
    with closing(sqlite3.connect(orders_db)) as connection, connection:
        connection.execute("INSERT INTO orders VALUES (?, ?)", (1, checkout_total(6_000)))

    with closing(sqlite3.connect(orders_db)) as connection:
        saved_order = connection.execute("SELECT total FROM orders WHERE id = ?", (1,)).fetchone()
    assert saved_order == (5_400,)


def test_fails():
    """Заказ ровно на пороге тоже должен получить скидку."""
    assert checkout_total(5_000) == 4_500, "Скидка 10% должна применяться уже при заказе на 5 000 ₽"


def test_times_out(orders_db):
    """Создание заказа ждёт, пока другая транзакция освободит базу."""
    with closing(sqlite3.connect(orders_db)) as warehouse:
        warehouse.execute("BEGIN IMMEDIATE")
        with closing(sqlite3.connect(orders_db, timeout=15)) as checkout, checkout:
            checkout.execute("INSERT INTO orders VALUES (?, ?)", (1, checkout_total(6_000)))


def test_order_rejects_duplicate_id(orders_db):
    """Повторная отправка заказа не создаёт дубликат."""
    with closing(sqlite3.connect(orders_db)) as connection, connection:
        connection.execute("INSERT INTO orders VALUES (?, ?)", (1, 5_400))
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO orders VALUES (?, ?)", (1, 5_400))
        assert connection.execute("SELECT COUNT(*) FROM orders").fetchone() == (1,)


def test_order_below_discount_threshold():
    """Заказ ниже порога оплачивается без скидки."""
    assert checkout_total(4_999) == 4_999
