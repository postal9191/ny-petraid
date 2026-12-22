# вРотЕнот 1.1.2 — проверка сборки

Причина, почему у человека с чистой установкой походы не отправлялись (кормление, автомат
и сбор награды при этом работали): в `_DEFAULTS` стояло `recipePolicy: 'preset'` и
`allowGold: 0`. Автоподбор рецептов на чистом аккаунте не находит ничего доступного без
золота (все публичные не-золотые рецепты требуют фрагменты/гудисы/ивентовые предметы),
уходит в `_mixedSlots`, а там либо нет 310 000 серебра на самый дешёвый микс, либо
сервер отклоняет самодельный набор. В рабочем конфиге автора `recipePolicy: 'repeat'`,
`replaySlots: [4, 12, 25]` — поэтому у него всё работало.

| Важность | Проблема | Изменение |
|---|---|---|
| Высокая | Чистая установка вставала в `preset` (автоподбор) и не повторяла поход | `_DEFAULTS['recipePolicy'] = 'repeat'`; `_DEFAULTS['configVersion'] = 2` |
| Высокая | Старый `config.json` от 1.1.1 хранил авто-записанный `"preset"` и перекрыл бы новый дефолт | `_migrateConfig`: файл без `configVersion` с `preset` и пустыми `priorityReceipts`/`fixedSlots`/`replaySlots` переводится в `repeat` и сохраняется; миграция вызывается в `_loadConfig`, `_maybeReloadConfig` и `_Panel._readConfig` |
| Высокая | В окне настроек пункт «Авто — повторять последний поход» не включал `repeat` при пустых `replaySlots` (`[] == []`) | `_onChanged`: выбор `raidChoice` теперь отдельно проверяет `recipePolicy != 'repeat'` |
| Средняя | Переключение посторонней галочки могло сбросить закреплённый поход: радио `raidChoice` применялось, даже когда выбор не менялся | `raidChoice` применяется только если значение отличается от `applied`/baseline |
| Средняя | У ручного (смешанного) похода в `raidStatistics` нет `receiptID`, и повтор его не находил | `_statsSlots` берёт `components`/`componentIDs` из самой свежей записи статистики, а `receiptID` остаётся запасным путём (`_statComponents`) |
| Низкая | Непонятно, что делать при первом запуске без истории походов | Лог: `repeat mode: no slots known yet — start one raid in the game manually once...` |

## Проверки

- Python 2.7.18, `tests/test_logic.py`: 78 тестов, 232 проверки, 0 ошибок.
- Новые тесты: чистый конфиг + `raidStatistics.components` → повтор тех же слотов;
  ручной поход без `receiptID`; захват идущего похода в `replay.json` и повтор после
  завершения; миграция старого `preset`-конфига (сохраняется на диск, версия 2);
  сохранение явного `preset` с `priorityReceipts` и `preset` на схеме v2;
  выбор «Авто» включает `repeat` и очищает `replaySlots`; переключение `sendRaid`
  при неизменном радио не сбрасывает закреплённый поход.
- `fresh()` в тестах теперь явно выставляет `recipePolicy='preset'` — старые тесты
  автоподбора продолжают проверять именно его, а дефолт проверяется отдельно.
- Сборка `ny.petraid_1.1.2.mtmod`: 2 файла, ZIP_STORED, сигнатура `03f30d0a`,
  `co_filename` = `res/scripts/client/gui/mods/mod_nyPetRaid.py`, абсолютных путей нет,
  в `.pyc` строка версии `1.1.2` и дефолты `configVersion: _CFG_VERSION`,
  `recipePolicy: 'repeat'` (проверено декомпиляцией архива).
- `release/ny-petraid_1.1.2_mods.zip`: `README.txt`, `mods/1.47.0.0/ny.petraid_1.1.2.mtmod`,
  обе зависимости (`izeberg.modssettingsapi_1.7.1`, `me.poliroid.modslistapi_1.6.01`).

## Что проверить в ангаре

На сервере операции не выполнялись. После замены архива и перезапуска в `raccoon.log`
ожидается `ny.petraid 1.1.2 started` и строка `config migrated to v2: recipePolicy=repeat`
(если конфиг остался от 1.1.1). На чистом аккаунте: `repeat: slots=[...] source=statistics`
(или `saved` после захвата идущего похода) и `start raid receipt=repeat ...`.
Если походов ещё не было — `skip: repeat mode: no slots known yet`, нужно один раз
отправить поход вручную.
