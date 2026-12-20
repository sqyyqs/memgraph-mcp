# Локальное хранилище Neo4j Community

Из корня проекта нужны Python 3.12+, uv и Docker Compose v2 с поддержкой
`up --wait`. [Compose](../compose.yaml) запускает Neo4j Community 5.26.12.
Bolt доступен на 127.0.0.1. При занятом порте задайте `export MEMGRAPH_PORT=17687`.
В zsh введите собственный пароль длиной от восьми символов и сохраните его
для повторных запусков с тем же томом.

```zsh
uv sync --locked
read -rs 'MEMGRAPH_PASSWORD?Neo4j password: '
export MEMGRAPH_PASSWORD
docker compose --env-file /dev/null up -d --wait
```

## Запись и чтение

Пример использует отдельный проект demo8. Инициализация схемы идемпотентна.

```sh
uv run python - <<'PY'
import os
from neo4j import GraphDatabase
from memgraph_mcp.contract import Entity, Episode
from memgraph_mcp.storage import Assertion, MemoryStore, initialize

uri = "bolt://127.0.0.1:" + os.getenv("MEMGRAPH_PORT", "7687")
with GraphDatabase.driver(uri, auth=("neo4j", os.environ["MEMGRAPH_PASSWORD"])) as driver:
    initialize(driver)
    store = MemoryStore(driver, "demo8")
    episode = Episode(group_id="demo8", episode_id="E1", agent_id="A",
                      source="manual:D1", speaker="Mira", event_time=None,
                      text="Код стенда — RED-17")
    fact = Assertion(subject=Entity(entity_id="X", name="Стенд"),
                     predicate="code", value="RED-17")
    receipt = store.write(episode, [fact])
    print(receipt)
    print(store.read(receipt.fact_ids[0]))
PY
```

Остановите контейнер командой `docker compose --env-file /dev/null down`.
Том `graph-data` сохраняется. Повторите запуск и пример с прежним паролем.
Ожидается статус `replayed` с исходными ID и временем.

## Границы операций

[MemoryStore](../src/memgraph_mcp/storage.py) получает разрешённый проект от вызывающего кода.
Доверенный сервер проверяет права до создания объекта. Идентификаторы локальны для проекта.
Схема соответствует [контракту](contract.md) и [ADR-0002](adr/0002-neo4j-storage.md).

- `initialize` создаёт ограничения уникальности с индексами для пар
  `group_id` и локального ключа Agent, Source, Episode, Fact, Entity.
  Для выборок по времени добавлен индекс Episode по проекту и времени события.
- `write` принимает уже извлечённые утверждения. Для сущности сохраняется первое имя
  по ID. Литерал хранится в value, ссылка на другую сущность задаётся через target.
  Запись эпизода и связей атомарна. Первый успешный запрос фиксирует список фактов.
  Повтор сравнивает поля эпизода с приведением времени к UTC. Изменение эпизода
  вызывает `EpisodeConflictError`, чужой проект — `PermissionError`.
- `read` по ID факта возвращает Fact и свидетельство через SUPPORTS, WROTE и FROM.
  Отсутствующий ID даёт `None`. Время события может быть неизвестно.
- `clear()` удаляет все данные модели в проекте данного экземпляра. Вызывайте его
  только для проекта, который требуется очистить. Посторонние связи с удаляемыми
  узлами приведут к откату операции.
- При отказе подключения после попыток драйвера возникает
  `StorageUnavailableError("UNAVAILABLE")`. Причина доступна в `__cause__`.
  Повторите запись с тем же ID после восстановления связи.

## Интеграционная проверка

```sh
RUN_NEO4J=1 make check
```

[Тест](../tests/test_storage.py) создаёт отдельный Compose-проект со случайным
паролем, свободным портом и временным томом. Проверяет параллельный повтор,
изменение текста, пустой эпизод, одинаковые локальные ID в red и blue, связь
между сущностями и свойства факта. После остановки проверяет ошибку подключения,
затем пересоздаёт контейнер с тем же томом, читает данные и очищает red,
проверяя сохранность blue. В конце удаляет собственный тестовый том.
Обычный `make check` пропускает сценарий Docker и проверяет отказ подключения локально.
