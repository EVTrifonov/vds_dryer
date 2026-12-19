# VDS Dryer

Плагин управления сушилкой филамента **Flashforge VDS** для прошивки **Z-Mod**.

Управляет двухкамерной сушилкой VDS через UART, публикует данные датчиков камер в Moonraker и предоставляет G-code макросы для запуска, остановки и мониторинга сушки.

## Возможности

- **Управление двумя камерами** — независимая или одновременная сушка камер A и B
- **Температура камер** — отображается во Fluidd и Home Assistant
- **Авто-осушение** — настраиваемый порог влажности и целевое значение
- **3 пресета** — хранятся в EEPROM сушилки, редактируются через макросы
- **Проверка перед печатью** — предупреждает если влажность филамента превышает порог
- **Уведомления в Telegram** — смена состояния, прогресс, ошибки (требуется плагин `notify` или `telegram_notify`)

## Совместимость

- **Принтеры**: Creator 5, Creator 5 Pro (с подключённой сушилкой VDS через 4-pin кабель)
- **Прошивка**: Z-Mod 1.7.x+

> На Flashforge Creator 5/5 Pro VDS подключается к `/dev/ttyS3`. Порт можно изменить в конфиге.

## Установка

1. Добавить в moonraker.conf

```ini
[update_manager vds_dryer]
type: git_repo
channel: dev
path: /root/printer_data/config/mod_data/plugins/vds_dryer
origin: https://github.com/EVTrifonov/vds_dryer
is_system_service: False
primary_branch: main
```

2. Обновить репозиторий vds_dryer
3. Выполнить команду: ENABLE_PLUGIN name=vds_dryer

## Удаление

Выполнить команду: DISABLE_PLUGIN name=vds_dryer

## Настройка

Редактируйте `mod_data/plugins/vds_dryer/vds_dryer.cfg` (или переопределите в `printer.cfg`):

| Параметр | По умолчанию | Описание |
|----------|--------------|----------|
| `baud` | `115200` | Скорость порта |
| `default_temp` | `55` | Температура сушки по умолчанию (°C, 45–85) |
| `default_time` | `240` | Время сушки по умолчанию (минуты, 60–2880) |
| `poll_interval` | `5.0` | Интервал опроса статуса (секунды) |
| `serial` | `/dev/ttyS3` | Порт UART |
| `telegram_macro` | `TGNOTIFY` | Имя макроса уведомлений |
| `telegram_notify` | `True` | Отправлять уведомления в Telegram |
| `telegram_preprint_notify` | `False` | Отправлять предупреждение перед печатью в Telegram |
| `telegram_progress_interval` | `30` | Интервал уведомлений о прогрессе (минуты, 0=выкл) |
| `timeout` | `2.0` | Таймаут UART (секунды) |

## Макросы

| Макрос | Описание |
|--------|----------|
| `VDS_CHECK_PREPRINT` | Проверка влажности перед печатью (CHAMBER) |
| `VDS_CONFIG` | Просмотр или настройка конфигурации (THRESHOLD, TARGET, SOUND, NOTIFY) |
| `VDS_FACTORY_RESET` | Заводской сброс (CONFIRM=YES) |
| `VDS_FAN` | Управление вентиляторами (ENABLE 0/1) |
| `VDS_HUMIDITY_MODE` | Просмотр или настройка авто-осушения (CHAMBER, необязательный ENABLE) |
| `VDS_PAUSE` | Пауза сушки (CHAMBER) |
| `VDS_RAW` | Отправка сырой команды (отладка) |
| `VDS_RESET_STATS` | Сброс счётчиков наработки |
| `VDS_SET_PRESET` | Редактирование пресета (PRESET, TEMP, MINS) |
| `VDS_START` | Запуск сушки (CHAMBER; необязательные PRESET, TEMP, MINS; пресет имеет приоритет над TEMP/MINS, если TEMP/MINS не указаны — значения из конфига) |
| `VDS_STATS` | Наработка камер (CHAMBER) |
| `VDS_STATUS` | Полный статус |
| `VDS_STOP` | Остановка сушки (CHAMBER) |

`CHAMBER`: `0` или `AB` = обе камеры, `1` или `A` = камера A, `2` или `B` = камера B.

## Протокол

Основан на [документации протокола Flashforge VDS](https://gitlab.com/parallel-7/flashforge-api-docs/-/wikis/Creator-5-VDS-Drying-Box).

| Команда | Описание |
|---------|----------|
| `M10 C<ch> L<temp> S<mins>` | Запуск сушки |
| `M11 C<ch>` | Остановка сушки |
| `M12 C<ch>` | Пауза сушки |
| `M13 C<ch> L<0\|1>` | Режим влажности вкл/выкл |
| `M14` | Опрос статуса (обе камеры) |
| `M15` | Сброс счётчиков наработки |
| `M16` | Версия прошивки |
| `M18 C<0\|1>` | Управление вентиляторами (инвертированная логика) |
| `M20` | Заводской сброс |
| `M21 A..J` | Запись конфигурации |
| `M22` | Чтение конфигурации |
