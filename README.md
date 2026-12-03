# Свободные корты ТЦ «Спартак»

`check_courts.py` проверяет свободные слоты аренды через JSON API виджета 1С:Фитнес
(`reservi.ru/api-fit1c/json/v2/`, метод `getFitCalendar`). Нужен только Python 3, внешних зависимостей нет.

```bash
./check_courts.py                              # все корты на 4 недели
./check_courts.py --surface хард --from 19:00  # хард, вечер
./check_courts.py --weekdays 5,6 --json        # выходные, JSON
./check_courts.py --only-new --notify          # только новые слоты + уведомление macOS
```

`--only-new` сравнивает результат с прошлым запуском (`.seen_slots.json`), поэтому периодическая
проверка уведомляет только о появившихся слотах (например, когда кто-то отменил бронь).
Полный прогон занимает около 2 минут (около 80 запросов с паузой 0.5 с).

## Периодическая проверка (раз в 2 часа)

### Вариант 1. launchd на Mac (рекомендуется)
Если Mac спал, launchd догонит пропущенный запуск после пробуждения (cron так не умеет).
```bash
cp com.tennis.check-courts.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.tennis.check-courts.plist   # включить
launchctl start com.tennis.check-courts                              # прогнать сейчас
tail -f logs/check_courts.log
launchctl unload ~/Library/LaunchAgents/com.tennis.check-courts.plist # выключить
```
Аргументы (фильтры по времени, дням, покрытию) задаются в `ProgramArguments` в plist.

### Вариант 2. cron
`crontab -e` и строка:
```
0 */2 * * * /usr/bin/python3 /path/to/tennis_booking/check_courts.py --only-new --notify >> /path/to/tennis_booking/logs/check_courts.log 2>&1
```
Если Mac спит, запуск пропускается. Уведомления из cron иногда не показываются из-за ограничений macOS.

### Вариант 3. Сервер или VPS + Telegram (работает, даже когда ноут выключен)
Тот же cron на любом Linux-сервере, а уведомления отправляются в Telegram:
1. Создай бота у @BotFather, получи токен.
2. Напиши боту что-нибудь, затем возьми `chat_id` из `https://api.telegram.org/bot<TOKEN>/getUpdates`.
3. Добавь задачу в cron:
   ```
   0 */2 * * * TG_TOKEN=... TG_CHAT_ID=... python3 /path/check_courts.py --only-new >> /var/log/courts.log 2>&1
   ```
Telegram можно включить и в вариантах 1 и 2 (в plist есть закомментированный блок `EnvironmentVariables`).

### Вариант 4. GitHub Actions (бесплатно, без своего сервера)
Workflow с `schedule: cron: '0 */2 * * *'`, который запускает скрипт с Telegram-уведомлениями.
Минусы: файл `.seen_slots.json` между запусками нужно хранить в кеше или артефакте, раннеры
работают из-за рубежа (reservi.ru может их блокировать, это не проверено), а cron в Actions может
запускаться с задержкой.

## Оговорки
- Структурированные слоты берутся из отладочного поля `_debug.rental_times`. Если его уберут,
  скрипт упадёт с понятной ошибкой, и тогда придётся разбирать HTML из `SLIDER.LIST`.
- Цена берётся для первой услуги корта («до N человек»). Для «от N человек» она выше.
- Это внутреннее API виджета, не публичное. Чаще раза в час-два опрашивать его не стоит.
