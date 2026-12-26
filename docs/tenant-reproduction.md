# Повторное сравнение на ПК

Запускайте из корня проекта с Python 3.10+ и Docker Engine на Linux x86-64 с cgroup v2. Для отдельного архива достаточно распаковать его и перейти в каталог zveno-tenant. Подмодуль, Bun и CMS для этого опыта не требуются. Полный протокол находится в [tenant-protocol.md](tenant-protocol.md).

## Сверка ноутбука без Docker

```sh
python3 -m experiments.tenant_verify results/tenant-mac
```

Программа воспроизводит порядок команд по исходному коду, сверяет SQL, коды ответа, метки, контрольные суммы снимков и соответствие хеша выгрузки входу восстановления. Затем заново вычисляет сводку из журналов и сравнивает байты CSV. Сами дампы не сохранены. Как и любая локальная проверка журналов, она не удостоверяет подлинность таймера.

## Запуск отдельной серии

Оставьте узел свободным, отключите автоматический сон на время работы. Запускайте от обычного пользователя с доступом к Docker. Стенд использует только новые изолированные контейнеры с синтетическими данными. Не подключайте к нему рабочие базы. Образы нужны локально, при отсутствии скрипт ниже загружает их по закреплённым дайджестам.

```bash
set -e
test -f /sys/fs/cgroup/cgroup.controllers
docker info --format '{{.CgroupVersion}} {{.Architecture}}'
for image in $(python3 -c 'from experiments.db import IMAGES; print(*IMAGES.values())'); do
  docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
done
python3 -m experiments.tenant out/tenant-pc-smoke --smoke
python3 -m experiments.tenant_verify out/tenant-pc-smoke --write
python3 -m experiments.tenant out/tenant-pc
python3 -m experiments.tenant_verify out/tenant-pc --write
python3 -m experiments.tenant_verify out/tenant-pc
```

Каждый каталог создаётся один раз. После сбоя сохраните журналы и укажите другой путь. При повторной проверке существующего CSV опустите --write. Все 27 журналов, manifest.json и summary.csv из out/tenant-pc нужны для сравнения. Короткий профиль не объединяйте с полной серией. На ноутбуке обе команды запуска выполняли через caffeinate -i.

## Чтение сводки

Каждая строка описывает размер и конфигурацию. trials, foreign_denials и recoveries — количества, auto_notes — доступность своей новой таблицы до отдельной выдачи прав. Остальные столбцы — медианы по блокам. provision_ms относится ко всем сайтам вместе. notes_ms не включает отдельную выдачу прав, пустое grant_ms означает отсутствие отдельной команды. read_ms и write_ms относятся к 500 операциям. dump_ms и restore_ms относятся только к A, drop_ms измерен отдельно. ready_bytes и loaded_bytes учитывают файловый кеш. Поля с anon отражают анонимную память. Размер дампа зависит от формата и служебной информации.
