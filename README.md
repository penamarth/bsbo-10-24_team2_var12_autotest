# Система тестирования знаний
Конструктор контрольных на Flask и SQLite. Преподаватель создаёт черновик, добавляет вопросы трёх типов, смотрит контрольную глазами студента и отмечает её готовой для назначения группе.

## Запуск на Windows

Открой PowerShell в папке `knowledge-testing-team`. Нужен Python 3.10 или новее.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m flask --app demo run
```

Открой [http://127.0.0.1:5000](http://127.0.0.1:5000). В деморежиме уже выбран преподаватель и создана контрольная «Основы UML». Изменения сохраняются между запусками в `instance/quiz-demo.sqlite3`. Остановка сервера — Ctrl+C.

Для Linux и macOS выполни `python3 -m venv .venv`, затем используй `.venv/bin/python` вместо пути к Windows-интерпретатору.


```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pytest -v tests/test_quizzes.py -k frozen
```

### Подключение модулей

`app.create_app()` регистрирует `quizzes.bp` и подхватывает `bp` из добавленных командой файлов `assignments.py`, `attempts.py`, `grading.py`, `results.py`. За вход и выбор аккаунта отвечает модуль Полины. Конструктор читает `session["user_id"]`, проверяет роль по таблице `users` и открывает только тесты текущего автора. Для перехода с главной страницы предусмотрен обработчик `assignments.login`.

Для общей базы сначала добавьте SQL модуля назначений с таблицами `users`, `groups`, `assignments`, затем выполните команды ниже. `init-db` повторно применима и сохраняет данные. Между первой и второй командами загрузите учебных пользователей Полины. Вместо `1` подставьте реальный ID преподавателя.

```powershell
.\.venv\Scripts\python.exe -m flask --app app init-db
.\.venv\Scripts\python.exe -m flask --app app seed-quiz --teacher-id 1
.\.venv\Scripts\python.exe -m flask --app app run
```

В командном режиме используется `instance/quiz.sqlite3`. `db.get_db()` возвращает одно соединение SQLite на контекст Flask с включёнными внешними ключами. Инициализация читает имеющиеся файлы из `sql/` в порядке `assignments`, `quizzes`, `attempts`, `grading`. Триггер первого назначения устанавливает `quizzes.locked`. Повторная загрузка примера сохраняет существующую контрольную «Основы UML» этого преподавателя.

## Материалы

- Сценарий подготовки теста с основным ходом и отказами. [UC-01](scenarios/01-create-quiz.md)
- Диаграмма последовательности создания контрольной. [Открыть SVG](uml/01-create-quiz.svg) · [Исходник PlantUML](uml/01-create-quiz.puml)
- Общая схема агрегатов. [Открыть SVG](uml/aggregates.svg) · [Исходник PlantUML](uml/aggregates.puml)
- Полная диаграмма классов. [Диаграмма](uml/classes.svg) · [Общий план](team-plan.docx)
