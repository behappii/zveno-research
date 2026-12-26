# Проверка и воспроизведение исследования

Выполните [проверку архивов](../README.ru.md#проверка-архивов) из корня репозитория. Файл `results/SHA256SUMS` охватывает данные всех трёх каталогов и патч для macOS. Две завершённые серии проверяются независимо. В `results/paused-desktop` сохранились только пять принятых точек из 18, поэтому сводки для этого каталога нет.

## Основная серия на Linux x86-64

Из корня текущего репозитория создайте отдельную рабочую копию. Обе исторические версии стенда используют Zveno `9175cff`. Для установки подмодуля нужен доступ к соседнему репозиторию `../zveno.git` на том же сервере.

```sh
git worktree add --detach ../zveno-primary 5d876bb
cd ../zveno-primary
git submodule update --init
bash scripts/run.sh smoke out/check-install
bash scripts/run.sh full out/series
bash scripts/run.sh verify-archive out/series
```

Контейнеры используют одноразовые базы без внешних портов. Доступ без пароля рассчитан только на эту изолированную среду. После прерывания сохраните неполную серию и проверьте оставшиеся контейнеры. Для нового запуска используйте свободный каталог.

## Независимый повтор на macOS ARM64

Для повтора нужны Docker Desktop, Bash, Python 3.10+ без оптимизации и patch. Патч появился после измерений, поэтому перенесите его из текущей версии в отдельную рабочую копию. Он меняет сбор сведений о системе и определение частоты тиков. Протокол и код измерителей остаются прежними. [Условия эксперимента на ноутбуке](../results/replay/README.md) отличаются от исходного протокола.

```sh
git worktree add --detach ../zveno-replay b480fe7
mkdir -p ../zveno-replay/out
cp results/replay/macos.patch ../zveno-replay/out/
cd ../zveno-replay
git submodule update --init
patch -o out/mac-run.py scripts/run.py < out/macos.patch
shasum -a 256 out/mac-run.py
```

Сверьте SHA-256 с полем `coordinator_sha256` в [манифесте](../results/replay/manifest.json). Затем из той же рабочей копии выполните команды ниже.

```sh
set -e
unset LAB_IMAGE
for image in $(python3 -c 'from experiments.db import IMAGES; print(*IMAGES.values())'); do
  docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
done
docker compose build runner
docker compose run --rm --no-deps -e LOAD_TEST=1 runner
python3 -m unittest discover -s tests
export PYTHONPATH="$PWD/scripts"
caffeinate -i python3 -u out/mac-run.py smoke out/mac-smoke
caffeinate -i python3 -u out/mac-run.py full out/mac-full
bash scripts/run.sh verify-archive out/mac-full
```

## Как читать результаты

До начала нагрузки вход на втором синтетическом сайте вернул 401 в основной и незавершённой сериях на ПК. Проверку повторили на свежем кластере без изменения образа, измерителей и расписания точек. В версии `b480fe7` автоматизирован один повтор для этого конкретного отказа. При других ошибках изоляции выполнение прерывается. Причина отказа не установлена. На ноутбуке все точки приняты с первой попытки.

| Проверка | Источники в каталоге серии | Раздел summary.json |
|---|---|---|
| Права и маршрутизация | isolation/isolation.json и guard/isolation.json каждой точки | isolation |
| Три пары СУБД | db.json, запросы и снимки | db |
| Таблица 1, рисунок 2 | writes/*.csv и контрольные JSON | writes |
| Таблица 2, рисунок 3 | load/*-50-*/events.json, samples.jsonl, ops.jsonl.gz | load, idle2, peakConnections и phases |
| Таблица 3, рисунок 4 | load/*/ready.json и ops.jsonl.gz | comparison |
| Длинный контроль | extended/ | extended |

В attempts.jsonl приведён ход работ. Непринятые попытки сохраняются отдельно с суффиксом .failed-1. В основной серии сон компьютера прервал ondemand-10-1, а предварительный вход завершился отказом перед current-1-2. В измерениях учитываются только вторые попытки этих точек. Журнал фиксирует время обнаружения и регистрации отказа, которое может отличаться от времени самой ошибки.

В матрице каждой полной серии 178 932 операции. Длительный контроль из 27 160 операций учитывается отдельно. Время подготовки и создания ролей не входит в миграцию. Время индексации включает установку соединения для каждой схемы. Общее число запросов в секунду постоянно внутри фазы, поэтому при росте числа сайтов частота чтения одного сайта падает. Опыты с СУБД измеряют две конкретные конфигурации с клиентами командной строки. Проценты проб ожидания нельзя интерпретировать как долю времени. См. [методику](protocol.md).
