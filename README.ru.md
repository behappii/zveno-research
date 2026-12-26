# zveno-research

[English](README.md) · Русский

Стенд для проверки изоляции сайтов, одновременной публикации записей и управления соединениями с базой данных в [Zveno](https://github.com/behappii/zveno). В репозитории сохранены основная серия на ПК с Linux и независимый повтор на ноутбуке Apple.

## Результаты для 50 сайтов

На обеих машинах режим по требованию освободил все 50 соединений приложения во время простоя. При этом вырос 95-й процентиль задержки первых чтений после простоя. Пиковое число соединений в обоих режимах достигло 51 с учётом наблюдателя.

| Компьютер | Соединения | У приложения в конце простоя | p95 обычных чтений HTTP, мс | p95 после простоя, мс |
|---|---|---:|---:|---:|
| [Ryzen 7 9700X](results/primary/summary.json) | Постоянные | 50 | 2,462 | 1,636 |
| Ryzen 7 9700X | По требованию | 0 | 2,265 | 6,876 |
| [Apple M3 Pro](results/replay/summary.json) | Постоянные | 50 | 12,942 | 4,585 |
| Apple M3 Pro | По требованию | 0 | 13,602 | 11,259 |

В таблице приведены медианы трёх повторов. Общая частота запросов постоянна внутри каждой фазы. В каждой завершённой серии выполнено 178 932 операции для 1, 10 и 50 сайтов и ещё 27 160 в длительном контроле. Сравнивайте режимы внутри одной машины. [На ноутбуке](results/replay/README.md) использовался Docker Desktop под macOS ARM64, питание переключилось с батареи на сеть. [Прерванный повтор на ПК](results/paused-desktop/) исключён из расчётов.

## Проверка архивов

Выполните из корня репозитория в Bash с Python 3.10+ без оптимизации. Сводки JSON и CSV пересчитываются без сети, Docker и подмодуля.

```sh
shasum -a 256 -c results/SHA256SUMS  # Linux: sha256sum -c results/SHA256SUMS
bash scripts/run.sh verify-archive results/primary
bash scripts/run.sh verify-archive results/replay
```

## Новые замеры

Нужны чистая рабочая копия на Linux x86-64, Git, Python 3.10+, Docker Engine и Compose v2. Для первой сборки нужен доступ к реестрам образов и пакетов. Освободите ресурсы компьютера и для каждого запуска выбирайте новый каталог.

```sh
git submodule update --init
bash scripts/run.sh smoke out/check-install
bash scripts/run.sh verify-archive out/check-install
bash scripts/run.sh full out/series
bash scripts/run.sh verify-archive out/series
```

Текущая версия стенда использует Zveno `d4d80ec`. Обе серии проведены на Zveno `9175cff` со стендом `5d876bb` для ПК и `b480fe7` для ноутбука. Исходные версии, адаптация под macOS и правила повторных запусков описаны в [инструкции](docs/reproduction.md) и [протоколе](docs/protocol.md).

## Дополнительная серия с тремя конфигурациями

[Результаты на ноутбуке](results/tenant-mac/README.md) сопоставляют отдельные схемы и префиксы PostgreSQL с префиксами MySQL при 2, 10 и 50 сайтах. Это отдельный опыт без CMS. См. [протокол](docs/tenant-protocol.md) и [инструкции для ПК](docs/tenant-reproduction.md).

```sh
python3 -m experiments.tenant_verify results/tenant-mac
```

## Лицензии и цитирование

© 2026 Stepan Boyarkin.

- Собственный код стенда, включая [macos.patch](results/replay/macos.patch), распространяется по [лицензии MIT](LICENSE).
- Авторская документация и данные исследования в части охраняемых прав распространяются по [CC BY 4.0](LICENSE-CC-BY-4.0.txt). При распространении укажите автора Stepan Boyarkin, источник, ссылку на [лицензию](https://creativecommons.org/licenses/by/4.0/) и внесённые изменения. См. [CITATION.cff](CITATION.cff).
- [Zveno](vendor/zveno) и фрагменты его кода в архивах сохраняют MPL-2.0. Для сторонних компонентов действуют их собственные лицензии. См. `vendor/zveno/LICENSE` и `vendor/zveno/THIRD_PARTY_NOTICES`.
