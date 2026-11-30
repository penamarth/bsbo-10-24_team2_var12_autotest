from time import sleep


def test_passes():
    assert sum([1, 2]) == 3


def test_fails():
    assert 2 * 3 == 7, "Пример упавшей проверки"


def test_times_out():
    sleep(15)
