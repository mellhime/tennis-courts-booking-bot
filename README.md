# Свободные корты ТЦ «Спартак»

`check_courts.py` проверяет свободные слоты аренды через JSON API виджета 1С:Фитнес
(`reservi.ru/api-fit1c/json/v2/`, метод `getFitCalendar`). Нужен только Python 3, внешних зависимостей нет.
Как устроено API — в [docs/api.md](docs/api.md).

Адрес и ключ API задаются в файле `.env` рядом со скриптом (он в `.gitignore`) или в переменных окружения;
переменные окружения имеют приоритет над `.env`:
```bash
cat > .env <<'EOF'
API_URL=https://reservi.ru/api-fit1c/json/v2/
API_KEY=...
EOF
chmod 600 .env
```
`TG_TOKEN` и `TG_CHAT_ID` для уведомлений в Telegram тоже можно положить в `.env`.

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

### Вариант 1. cron на Mac
`crontab -e` и строка:
```
0 */2 * * * /usr/bin/python3 /path/to/tennis_booking/check_courts.py --only-new --notify >> /path/to/tennis_booking/logs/check_courts.log 2>&1
```
Если Mac спит, запуск пропускается. Уведомления из cron иногда не показываются из-за ограничений macOS.

### Вариант 2. Сервер или VPS + Telegram (работает, даже когда ноут выключен)
Тот же cron на любом Linux-сервере, а уведомления отправляются в Telegram:
1. Создай бота у @BotFather, получи токен.
2. Напиши боту что-нибудь, затем возьми `chat_id` из `https://api.telegram.org/bot<TOKEN>/getUpdates`.
3. Добавь задачу в cron:
   ```
   0 */2 * * * TG_TOKEN=... TG_CHAT_ID=... python3 /path/check_courts.py --only-new >> /var/log/courts.log 2>&1
   ```
Telegram можно включить и в варианте 1: достаточно добавить `TG_TOKEN` и `TG_CHAT_ID` в `.env`.

### Вариант 3. GitHub Actions (бесплатно, без своего сервера)
Workflow с `schedule: cron: '0 */2 * * *'`, который запускает скрипт с Telegram-уведомлениями.
Минусы: файл `.seen_slots.json` между запусками нужно хранить в кеше или артефакте, раннеры
работают из-за рубежа (reservi.ru может их блокировать, это не проверено), а cron в Actions может
запускаться с задержкой.

## Оговорки
- Это внутреннее API виджета, не публичное. Чаще раза в час-два опрашивать его не стоит.
- Цена берётся для первой услуги корта («до N человек»). Для «от N человек» она выше.
- Подробности и ограничения API — в [docs/api.md](docs/api.md).
