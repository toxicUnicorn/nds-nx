"""The window's words in Ukrainian and in English."""
LANGS = (("uk", "Українська"), ("en", "English"))
now = "uk"

WORDS = {
    # the side
    "game": ("Гра", "Game"), "console": ("Консоль", "Console"), "setup": ("Підготовка", "Setup"),
    "version": ("Версія %s", "Version %s"), "help_key": ("F1 — довідка", "F1 — help"),
    "missing": ("Чогось бракує", "Something is missing"),
    # the game: nothing chosen
    "game_sub": ("Перетворіть власний дамп гри Nintendo DS на програму для Switch.", "Turn your own Nintendo DS dump into a Switch app."),
    "drop": ("Перетягніть сюди дамп гри", "Drop your game dump here"),
    "drop_sub": ("Файл .nds, знятий із вашого картриджа", "A .nds file made from your own cartridge"),
    "or": ("або", "or"), "pick": ("Вибрати файл…", "Choose a file…"), "pick_other": ("Вибрати інший файл…", "Choose another file…"),
    "release": ("Відпустіть, щоб відкрити гру", "Release to open the game"),
    "own": ("nds-nx не шукає й не завантажує ігор — лише перетворює ваш власний дамп.",
            "nds-nx does not find or download games: it only converts your own dump."),
    "dump": ("Дамп гри", "Game dump"),
    "bad": ("Цей файл не схожий на дамп Nintendo DS", "This does not look like a Nintendo DS dump"),
    "bad_zip": ("«%s» — це архів. Розпакуйте його й виберіть файл із розширенням .nds.",
                "“%s” is an archive. Unpack it and choose the .nds file."),
    "bad_nds": ("У «%s» немає заголовка картриджа: файл пошкоджений або це не гра для DS.",
                "“%s” has no cartridge header: the file is damaged or is not a DS game."),
    "bad_read": ("Не вдалося прочитати «%s»: %s", "Could not read “%s”: %s"),
    # the game: chosen
    "chosen_sub": ("Перевірте назву файлу й зберіть гру.", "Check the file name and build the game."),
    "chosen": ("Вибрана гра", "Chosen game"), "change": ("Змінити файл…", "Change file…"),
    "maker": ("Видавець", "Publisher"), "code": ("Код гри", "Game code"), "size": ("Розмір", "Size"),
    "file_name": ("Назва файлу", "File name"),
    "file_help": ("Так файл називатиметься на консолі. Латиниця, цифри й дефіс.", "The file’s name on the console. Latin letters, digits and hyphens."),
    "best": ("Найкраща оптимізація", "Best optimisation"),
    "best_help": ("Гра працюватиме приблизно на 2 % швидше, але збирання триватиме вдвічі довше.",
                  "The game runs about 2% faster, but building takes twice as long."),
    "save_to": ("Збережу в", "Saves to"), "build": ("Зібрати", "Build"), "need_setup": ("Спершу завершіть підготовку", "Finish the setup first"),
    "mb": ("%s МБ", "%s MB"),
    # the game: being built
    "building_sub": ("Збирання триває. Вікно можна згорнути — nds-nx сповістить, коли все буде готово.",
                     "Building. You can minimise the window: nds-nx will tell you when it is done."),
    "for_switch": ("Файл для Switch", "Switch file"),
    "step1": ("Конвертація коду", "Conversion"), "step2": ("Компіляція", "Compilation"),
    "step1_h": ("Крок 1 з 2: конвертую код гри", "Step 1 of 2: converting the game’s code"),
    "step1_p": ("Перетворюю машинний код DS на код, який розуміє Switch.", "Turning the DS machine code into code the Switch can run."),
    "step2_h": ("Крок 2 з 2: компілюю", "Step 2 of 2: compiling"),
    "step2_p": ("Компілятор створює з конвертованого коду програму для Switch.", "The compiler makes a Switch program of the converted code."),
    "files_of": ("файлів %s з %s", "files %s of %s"), "parts_of": ("частин %s з %s", "parts %s of %s"), "passed": ("минуло %s", "%s elapsed"),
    "stop": ("Зупинити", "Stop"), "stopping": ("Зупиняю…", "Stopping…"), "log": ("Журнал", "Log"),
    "show": ("Показати", "Show"), "hide": ("Згорнути", "Hide"), "copy": ("Копіювати", "Copy"), "copied": ("Скопійовано", "Copied"),
    # the game: built
    "done_sub": ("Гру зібрано. Надішліть її на консоль або відкрийте папку з файлом.", "The game is built. Send it to the console or open its folder."),
    "done_h": ("Готово за %s", "Done in %s"), "done_p": ("Обидва кроки пройшли без помилок.", "Both steps finished without errors."),
    "file": ("Файл", "File"), "folder": ("Папка", "Folder"), "to_console": ("Надіслати на консоль", "Send to the console"),
    "open_folder": ("Відкрити папку", "Open folder"), "show_log": ("Показати журнал · рядків: %s", "Show the log · lines: %s"),
    "hide_log": ("Згорнути журнал", "Hide the log"), "another": ("Зібрати іншу гру", "Build another game"),
    "min_s": ("%d хв %d с", "%d min %d s"), "s": ("%d с", "%d s"),
    "note_done": ("%s: гру зібрано", "%s is built"), "note_bad": ("%s: збирання не вдалося", "%s: the build failed"),
    # the game: not built
    "error_sub": ("Збирання зупинилося. Нижче — причина і що зробити.", "The build has stopped. Below: why, and what to do."),
    "error_h": ("Збирання не вдалося на кроці %d з 2", "The build failed at step %d of 2"),
    "why": ("Причина", "Reason"), "what": ("Що зробити", "What to do"), "again": ("Спробувати ще раз", "Try again"),
    "copy_log": ("Копіювати журнал", "Copy the log"), "options": ("Змінити параметри", "Change the options"),
    "e_memory": ("Компілятору забракло оперативної пам’яті.", "The compiler ran out of memory."),
    "e_memory_1": ("Закрийте браузер та інші програми, що займають багато пам’яті.", "Close the browser and other programs that use a lot of memory."),
    "e_memory_2": ("Зніміть прапорець «Найкраща оптимізація»: вона потребує найбільше пам’яті.", "Clear “Best optimisation”: it needs the most memory."),
    "e_memory_3": ("Натисніть «Спробувати ще раз». Зроблене збережено, збирання продовжиться.", "Press “Try again”. What is done is kept, and the build goes on from there."),
    "e_disk": ("На диску забракло місця.", "The disk is full."),
    "e_disk_1": ("Звільніть близько 1 ГБ на диску C:.", "Free about 1 GB on drive C:."),
    "e_disk_2": ("Натисніть «Спробувати ще раз».", "Press “Try again”."),
    "e_tools": ("Бракує інструментів для збирання.", "The build tools are missing."),
    "e_tools_1": ("Відкрийте «Підготовка» й завантажте інструменти.", "Open “Setup” and download the tools."),
    "e_tools_2": ("Поверніться сюди й натисніть «Спробувати ще раз».", "Come back here and press “Try again”."),
    "e_translate": ("nds-nx не зміг конвертувати код цієї гри.", "nds-nx could not convert this game’s code."),
    "e_compile": ("Компілятор не прийняв код цієї гри.", "The compiler rejected this game’s code."),
    "e_code_1": ("Натисніть «Спробувати ще раз»: можливо, збій був тимчасовим.", "Press “Try again”: it may have been a passing failure."),
    "e_code_2": ("Якщо не допомогло, скопіюйте журнал і додайте його до повідомлення про помилку.",
                 "If it does not help, copy the log and add it to a bug report."),
    # the console
    "empty_sub": ("Надішліть зібрану гру на Switch.", "Send a built game to the Switch."),
    "empty_h": ("Ще немає зібраних ігор", "No built games yet"),
    "empty_p": ("Зберіть гру на екрані «Гра» — вона з’явиться тут.", "Build a game on the “Game” screen and it will appear here."),
    "go_game": ("Перейти до гри", "Go to Game"),
    "console_sub": ("Виберіть гру і спосіб, а тоді надішліть її на Switch.", "Choose a game and a way, then send it to the Switch."),
    "sending_sub": ("Не від’єднуйте консоль, доки файл не дійде.", "Do not disconnect the console until the file is there."),
    "built": ("Зібрані ігри", "Built games"), "way": ("Спосіб", "Way"),
    "usb": ("USB-кабель", "USB cable"), "usb_sub": ("Найшвидше", "The fastest"),
    "card": ("SD-картка", "SD card"), "card_sub": ("Без кабелю й мережі", "No cable, no network"),
    "ftp": ("FTP", "FTP"), "ftp_sub": ("Через Wi‑Fi", "Over Wi‑Fi"),
    "usb_h": ("Під’єднайте Switch кабелем USB‑C", "Connect the Switch with a USB‑C cable"),
    "usb_p": ("На консолі відкрийте DBI й виберіть Run MTP responder.", "On the console open DBI and choose Run MTP responder."),
    "check": ("Перевірити зв’язок", "Test the connection"), "checking": ("Перевіряю…", "Checking…"), "unchecked": ("Не перевірено", "Not checked"),
    "card_h": ("Диск SD-картки", "The SD card’s drive"),
    "card_p": ("Вставте картку з консолі в комп’ютер. Після копіювання безпечно вийміть її.", "Put the console’s card into the PC. Eject it safely after copying."),
    "browse": ("Огляд…", "Browse…"), "card_ok": ("Картку знайдено · вільно %s ГБ", "Card found · %s GB free"),
    "card_none": ("Немає такого диска чи папки", "No such drive or folder"), "card_not": ("Немає папки switch: це не картка консолі", "No switch folder: not a console’s card"),
    "host": ("Адреса консолі", "Console address"), "port": ("Порт", "Port"),
    "ftp_p": ("Адресу й порт показує FTP-сервер на екрані консолі.", "The FTP server shows the address and the port on the console’s screen."),
    "ftp_ok": ("Зв’язок є · %d мс", "Connected · %d ms"),
    "usb_ok": ("Консоль під’єднано", "Console connected"),
    "send": ("Надіслати", "Send"), "cancel": ("Скасувати", "Cancel"),
    "sending": ("Надсилаю «%s»: %s", "Sending “%s”: %s"), "of": ("з", "of"), "speed": ("%s МБ/с", "%s MB/s"),
    "left_s": ("ще приблизно %s", "about %s left"),
    "usb_wait": ("Копіює Windows, відсотка вона не повідомляє · минуло %s", "Windows is copying and does not tell how far it is · %s elapsed"),
    "usb_replace": ("На консолі є стара версія. Windows запитає, чи вилучити її: погодьтеся.",
                    "An older version is on the console. Windows will ask whether to delete it: agree."),
    "sent": ("Надіслано: %s", "Sent: %s"), "sent_p": ("Гра є в Homebrew Menu консолі.", "The game is in the console’s Homebrew Menu."),
    "cancelled": ("Надсилання скасовано.", "Sending was cancelled."), "cancelled_usb": ("Надсилання скасовано. На консолі міг лишитися недописаний %s.", "Sending was cancelled. An incomplete %s may be left on the console."),
    "x_none": ("Консолі не видно", "The console is not visible"),
    "x_none_long": ("Консолі не видно. Під’єднайте її кабелем і запустіть на ній DBI → Run MTP responder.",
                    "The console is not visible. Connect it with a cable and start DBI → Run MTP responder on it."),
    "x_folder": ("Не вдалося відкрити папку switch на консолі.", "Could not open the folder switch on the console."),
    "x_not_ours": ("У папці switch на консолі вже є інша програма з такою назвою. Перейменуйте гру й надішліть ще раз.",
                "The console's switch folder already has another program of this name. Rename the game and send it again."),
    "x_kept": ("На консолі лишилася стара версія, тож нову не надіслано.", "The older version is still on the console, so the new one was not sent."),
    "x_time": ("Копіювання не завершилося.", "The copying did not finish."),
    "x_space": ("На SD-картці замало місця.", "There is not enough room on the SD card."),
    "x_address": ("Впишіть адресу консолі, наприклад 192.168.0.27.", "Enter the console’s address, for example 192.168.0.27."),
    "x_ftp": ("FTP: %s", "FTP: %s"), "x_other": ("Не вийшло: %s", "It failed: %s"), "x_ftp_short": ("Немає зв’язку", "No connection"),
    # the setup
    "setup_sub": ("Інструменти, якими nds-nx збирає ігри. Завантажуються один раз.", "The tools nds-nx builds games with. Downloaded once."),
    "t_gcc": ("Компілятор", "Compiler"), "t_gcc_p": ("GCC 15.2 для Windows із сайту Arm", "GCC 15.2 for Windows from Arm’s site"),
    "t_libs": ("Бібліотеки Switch", "Switch libraries"), "t_libs_p": ("libnx і deko3d з офіційного образу devkitPro", "libnx and deko3d from devkitPro’s official image"),
    "t_ninja": ("Ninja", "Ninja"), "t_ninja_p": ("Запускає компілятор на всіх ядрах процесора", "Runs the compiler on all the processor’s cores"),
    "have": ("Є", "Ready"), "have_not": ("Бракує", "Missing"),
    "get": ("Завантажити все", "Download everything"), "get_p": ("Близько 530 МБ, на диску займе 500 МБ. Права адміністратора не потрібні.",
                                                          "About 530 MB, 500 MB on the disk. No administrator rights are needed."),
    "getting": ("Завантажую інструменти", "Downloading the tools"), "unpacking": ("Розпаковую…", "Unpacking…"),
    "ready_h": ("Усе готово до збирання", "Everything is ready"), "ready_p": ("Виберіть дамп на екрані «Гра».", "Choose a dump on the “Game” screen."),
    "get_bad": ("Не вдалося завантажити: %s", "The download failed: %s"),
    # help
    "help": ("Довідка", "Help"), "close": ("Закрити", "Close"),
    "help_text": ("<ol style='margin:0'><li>На екрані «Підготовка» один раз завантажте інструменти.</li><li>На екрані «Гра» виберіть файл .nds зі свого картриджа.</li>"
                  "<li>Натисніть «Зібрати»: це 2–5 хвилин.</li><li>На екрані «Консоль» надішліть гру на Switch.</li>"
                  "<li>На консолі відкрийте Homebrew Menu й запустіть гру.</li></ol>"
                  "<p>У грі: натискання лівого стіка змінює розкладку екранів, «+» і «−» разом відкривають меню.</p>",
                  "<ol style='margin:0'><li>On “Setup”, download the tools once.</li><li>On “Game”, choose the .nds file of your own cartridge.</li>"
                  "<li>Press “Build”: it takes 2–5 minutes.</li><li>On “Console”, send the game to the Switch.</li>"
                  "<li>On the console open the Homebrew Menu and start the game.</li></ol>"
                  "<p>In a game: press the left stick to change the screens’ layout, + and − together to open the menu.</p>"),
}


def t(key, *args):
    s = WORDS[key][0 if now == "uk" else 1]
    return s % args if args else s


def number(x):
    """12.34 → 12,3 (12.3 in English); from a hundred on with no fraction."""
    s = "%.0f" % x if x >= 100 else "%.1f" % x
    return s.replace(".", ",") if now == "uk" else s
