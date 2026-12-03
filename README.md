# Deadlock Mod Manager

Менеджер модов для **Deadlock** (Valve, Steam AppID `1422450`) с каталогом
[GameBanana](https://gamebanana.com) (Game ID `20948`), установкой `.vpk` в
один клик, запуском игры **с модами / без модов (Vanilla)** и работой
в системном трее.

> Тёмный интерфейс в стиле [deadlockru.ru](https://deadlockru.ru/):
> тёмный зелёно-графитовый фон `#0d1110`, золотой акцент `#c8a96a`, шрифты
> `Unbounded` и `Golos Text` (встроены в приложение), фирменная эмблема
> «глаз в прицеле» — в шапке, иконке `.exe` и в трее.

[![CI](https://github.com/1YAZVA/Deadlock-Mod-Manager/actions/workflows/build.yml/badge.svg)](https://github.com/1YAZVA/Deadlock-Mod-Manager/actions/workflows/build.yml)
![Python](https://img.shields.io/badge/Python-3.11%2B-blue)
![License](https://img.shields.io/badge/License-MIT-green)
[![Download](https://img.shields.io/badge/%D0%A1%D0%BA%D0%B0%D1%87%D0%B0%D1%82%D1%8C-Setup__DLMM.exe-C8A96A)](https://github.com/1YAZVA/Deadlock-Mod-Manager/releases/latest/download/Setup_DLMM.exe)

## Возможности

| Блок | Что умеет |
| --- | --- |
| Каталог GameBanana | лента всех модов Deadlock (пагинация), превью, автор, категория/герой, лайки и просмотры, статус «установлен/не установлен», поиск по всему каталогу и фильтр загруженных карточек |
| Установка модов | скачивание файла мода (прогресс, скорость, отмена, проверка MD5), распаковка `.zip`, `.rar`, `.7z` и других архивов (`.vpk` внутри, включая многотомные `pakXX_dir.vpk` + части), копирование в `<игра>/game/citadel/addons/`, метаданные в локальной базе |
| Управление | включение/отключение (`.vpk` ↔ `.vpk.off`), удаление (вместе с частями многотомного VPK), открытие папки модов |
| Запуск игры | кнопки **«Играть с модами»** и **«Vanilla (без модов)»**: перед Vanilla-запуском папка `addons` временно переименовывается в `addons_vanilla_backup`, после выхода из игры (отслеживание процесса `citadel.exe`) моды возвращаются автоматически |
| Системный трей | закрытие окна сворачивает приложение в трей; меню: открыть, запустить с модами, запустить Vanilla, вернуть моды, выход; уведомления |
| Настройки | путь к игре (автоопределение через реестр Steam + `libraryfolders.vdf`), зеркало загрузок, сворачивание в трей, автозапуск с Windows, запуск игры после установки мода |
| Установка «в 1 клик» | регистрируется протокол `deadlock-mod-manager://` — кнопка «Mod installer» на странице мода GameBanana открывает приложение и сразу ставит мод |
| Установщик | `Setup_DLMM.exe` (Inno Setup): ярлыки, запись в «Установка и удаление программ», иконка из логотипа |

## Установка — один файл, без Python и других программ

Пользователю нужны два клика: скачать и запустить. Внутри установщика уже
всё — интерпретатор Python, PyQt6 и библиотеки (PyInstaller-сборка), поэтому
скачивать что-то ещё не нужно.

1. Скачайте **[`Setup_DLMM.exe`](https://github.com/1YAZVA/Deadlock-Mod-Manager/releases/latest/download/Setup_DLMM.exe)**
   со страницы [Releases](https://github.com/1YAZVA/Deadlock-Mod-Manager/releases/latest).
2. Установите («Далее → Установить», без прав администратора; ярлыки в
   «Пуск» и по галочке на рабочий стол).
3. Запустите — путь к игре определится автоматически; в противном случае
   укажите папку `steamapps/common/Citadel` на странице «Настройки».
4. Найдите мод в каталоге → **Установить** → **Играть с модами**.

Portable-вариант: `DeadlockModManager-Portable-win64.zip` из того же Release —
распаковать в любую папку и запустить `DeadlockModManager.exe`.

> SmartScreen при первом запуске может спросить подтверждение: «Подробнее» →
> «Выполнить в любом случае» (файл без платной цифровой подписи).

## Быстрый старт (разработчику)

```bat
git clone https://github.com/1YAZVA/Deadlock-Mod-Manager.git
cd Deadlock-Mod-Manager
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python run.py
```

Сборка `.exe` и установщика: [docs/BUILD.md](docs/BUILD.md) или одной командой
`scripts\build_exe.bat` (+ `iscc scripts\installer.iss`).

## Стек и почему так

**Python 3.11+ / PyQt6** — выбран как лучший баланс для этой задачи:

* `QSystemTrayIcon` встроен в PyQt6 — трей без сторонних библиотек и без
  потоковых костылей `pystray` (меню и события живут в одном Qt-цикле);
* `requests` + `QThread` — сеть не блокирует UI;
* PyInstaller + Inno Setup — проверенный путь «скрипт → Setup_DLMM.exe»;
* Qt Style Sheets позволяют целиком перерисовать интерфейс в стиле Deadlock.

Альтернатива на C# WPF (.NET 8 + Hardcodet.NotifyIcon.Wpf) остаётся валидной,
но требует .NET SDK и WiX/MSI-инфраструктуры; PyQt6-вариант короче и быстрее
в сопровождении. Границы модулей (API / файлы / трей / UI) не привязаны к GUI-
фреймворку — при желании ядро переносится на WPF без переписывания логики.

## Архитектура

```
Deadlock-Mod-Manager/
├── run.py                     # точка входа
├── dlmm/
│   ├── main.py                # QApplication, один экземпляр, трей, mmdl://
│   ├── config.py              # константы игры + настройки (%APPDATA%)
│   ├── paths.py               # ресурсы (PyInstaller-совместимые)
│   ├── api/gamebanana.py      # клиент GameBanana apiv11 + скачивание
│   ├── core/
│   │   ├── steam.py           # реестр Steam, поиск игры, steam://rungameid
│   │   ├── mods.py            # .vpk: установка/вкл-выкл/Vanilla-бэкап
│   │   └── system.py          # автозапуск, протокол, Проводник
│   └── ui/                    # PyQt6: окно, страницы, тема, трей, воркеры
├── tools/make_icons.py        # эмблема «глаз в прицеле» → icon.ico
├── scripts/build_exe.bat      # venv + PyInstaller
├── scripts/installer.iss      # Inno Setup → Setup_DLMM.exe
└── .github/workflows/build.yml# CI: [release]/тег v*/Run → Setup_DLMM.exe в Releases
```

Подробности: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) ·
макет и палитра: [docs/UI_UX.md](docs/UI_UX.md) ·
сборка: [docs/BUILD.md](docs/BUILD.md).

## Данные приложения

| Файл | Назначение |
| --- | --- |
| `%APPDATA%\DeadlockModManager\config.json` | настройки |
| `%APPDATA%\DeadlockModManager\installed.json` | метаданные установленных модов (id GameBanana, автор, дата) |
| `%APPDATA%\DeadlockModManager\dlmm.log` | лог |
| `<игра>\game\citadel\addons\` | сами `.vpk` |
| `<игра>\game\citadel\addons_vanilla_backup\` | временная папка Vanilla-режима |

## Замечания

* Моды устанавливаются в игру «как есть» — ставьте только то, чему доверяете.
* Проект не связан с Valve и GameBanana; Deadlock — торговая марка Valve.
* Лицензия — [MIT](LICENSE).

## Что нового в 1.0.3

* **Исправлено падение при загрузке превью** (`AttributeError: NetworkError.NoErrorError`) — каталог больше не закрывается при первом же превью.
* **Zip-архивы GameBanana** теперь устанавливаются: внутри находится `pakXX_dir.vpk`, приложение распаковывает его и копирует в `addons` (раньше `.zip` попадал в игру как есть и не работал).
* **RAR/7z/другие архивы** тоже поддерживаются: используется встроенный в Windows `tar.exe` (bsdtar), а при его отсутствии — 7-Zip или WinRAR.
* **Проверка MD5** скачанного файла и контроль размера — битая загрузка не устанавливается.
* **Отмена скачивания** действительно останавливает загрузку, а не только меняет подпись кнопки.
* **Потоки**: профиль/загрузка/каталог больше не пересоздают `QThread` на ходу; окна и сообщения создаются в GUI-потоке; HTTP-сессия отдельная для каждого потока.
* **Ссылка «в 1 клик»** передаётся уже запущенному приложению через локальный сокет (раньше второй экземпляр просто закрывался).
* **Настройки**: сохранение больше не снимает регистрацию протокола; битый `config.json` не роняет приложение; размер окна запоминается.
* **Vanilla**: нельзя запустить при работающей игре; при неудачном запуске Steam моды сразу возвращаются; аварийно оставшийся `addons_vanilla_backup` восстанавливается перед «Играть с модами».
* **Трей**: если системный трей недоступен, закрытие окна завершает приложение, а не прячет его навсегда.
* **Поиск по всему каталогу**: Enter или кнопка «Найти» ищут по всем ~13 тыс. модам Deadlock через `Util/Search/Results`, а не только по уже загруженным карточкам.

## Roadmap

- [x] серверный поиск (`Util/Search/Results`)
- [ ] сортировка каталога (лайки / просмотры / новые)
- [ ] фильтр по категориям/героям
- [x] проверка md5 файла после скачивания (`_sMd5Checksum` уже приходит из API)
- [ ] автообновление приложения
- [ ] подсветка конфликтующих модов (два мода на одного героя)
