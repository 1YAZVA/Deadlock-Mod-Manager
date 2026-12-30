"""Verified Deadlock hero category identity and official in-game portrait URLs."""
from __future__ import annotations

HERO_DETAILS = {
    33306: ('Абрамс', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/bull_sm.png'),
    33307: ('Бибоп', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/bebop_sm.png'),
    33308: ('Динамо', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/sumo_sm.png'),
    33310: ('Серый Коготь', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/archer_sm.png'),
    33311: ('Пелена', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/haze_sm.png'),
    33312: ('Инфернус', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/inferno_sm.png'),
    33313: ('Плющик', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/tengu_sm.png'),
    33314: ('Кельвин', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/kelvin_sm.png'),
    33315: ('Леди Гайст', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/spectre_sm.png'),
    33316: ('Хлыст', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/lash_sm.png'),
    33317: ('Макгиннис', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/engineer_sm.png'),
    33318: ('Мираж', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/mirage_sm.png'),
    33319: ('Мо и Мелкий', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/digger_sm.png'),
    33320: ('Парадокс', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/chrono_sm.png'),
    33321: ('Карман', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/synth_sm.png'),
    33322: ('Семь', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/gigawatt_sm.png'),
    33323: ('Заточка', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/shiv_sm.png'),
    33324: ('Виндикта', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/hornet_sm.png'),
    33325: ('Вязкус', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/viscous_sm.png'),
    33326: ('Дозорный', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/warden_sm.png'),
    33327: ('Тень', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/wraith_sm.png'),
    33328: ('Ямато', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/yamato_sm.png'),
    33330: ('Гадюка', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/kali_sm.png'),
    36472: ('Холлидей', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/astro_sm.png'),
    36529: ('Синклер', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/magician_sm.png'),
    39672: ('Пейдж', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/bookworm_sm.png'),
    39980: ('Виктор', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/frank_sm.png'),
    40060: ('Швейцар', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/doorman_sm.png'),
    41313: ('Мина', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/vampirebat_sm.png'),
    41491: ('Билли', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/punkgoat_sm.png'),
    41492: ('Скиталец', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/drifter_sm.png'),
    41649: ('Калико', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/nano_sm.png'),
    42671: ('Сильвер', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/werewolf_sm.png'),
    42672: ('Селеста', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/unicorn_sm.png'),
    42673: ('Аполлон', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/fencer_sm.png'),
    42674: ('Грейвс', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/necro_sm.png'),
    42675: ('Дрём', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/familiar_sm.png'),
    42676: ('Венатор', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/priest_sm.png'),
    49629: ('Крысиный король', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/ratking_sm.png'),
    49630: ('Дохлый Дэнни', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/deadpack_sm.png'),
    49631: ('Вайолет', 'https://deadlockru.ru/img/heroes/violet.webp'),
    49632: ('Баба', 'https://deadlockru.ru/img/heroes/baba.webp'),
    49633: ('Сестра Хэрроу', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/nurse_sm.png'),
    49634: ('Соломон', 'https://assets-bucket.deadlock-api.com/assets-api-res/images/heroes/chessmaster_sm.png'),
}

def hero_for_category(category_id):
    try:
        return HERO_DETAILS.get(int(category_id), ("", ""))
    except (TypeError, ValueError):
        return "", ""
