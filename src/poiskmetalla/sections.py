"""Маппинг разделов сайта poiskmetalla.ru и их параметров фильтрации.

Источник: функция show_inputs() из публичного inner.js сайта (зафиксирована
ручным проходом). Эта функция содержит исчерпывающий диспатч для каждой
секции — какие input-поля показывать в UI. Имена полей совпадают с именами
HTTP query-параметров.

Группы секций по endpoint-у:
    /search         — металлопрокат (kvadrat, krug, lenta, list, truba, ...)
    /search_santeh  — трубопроводная арматура (otvod, flanec, troynik, kran_*, ...)
    /search_metiz   — метизы (bolt, gajka, shpilka, ...)

Универсальные параметры (применимы к любой секции, всегда «видимы» в форме):
    model      — марка стали/сплава (в Offer она в поле mark)
    gost       — ГОСТ/DIN/ОСТ
    info       — уточняющая информация
    supplier   — фильтр по поставщику
    city       — текстовое поле города (для одиночного выбора)
    cityes[]   — массив городов/регионов (используем для географии)
    nalichie   — наличие (1=под заказ, 2=в наличии)
"""
from dataclasses import dataclass


SEARCH_PATHS: dict[str, str] = {
    "metall":  "/search",
    "torg":    "/search_torg",
    "santeh":  "/search_santeh",
    "metiz":   "/search_metiz",
}

UNIVERSAL_PARAMS: tuple[str, ...] = (
    "model", "gost", "info", "supplier", "city", "nalichie",
)


@dataclass(frozen=True)
class SectionInfo:
    """Описание раздела сайта."""

    key: str                          # имя в URL: "kvadrat"
    label: str                        # человеческое: "Квадрат"
    endpoint: str                     # "metall" | "santeh" | "metiz"
    params: tuple[str, ...]           # параметры, специфичные для секции

    def all_params(self) -> tuple[str, ...]:
        return tuple(self.params) + UNIVERSAL_PARAMS

    def is_known_param(self, name: str) -> bool:
        return name in self.params or name in UNIVERSAL_PARAMS


# --- /search: металлопрокат ---
_METALL = {
    "armatura":               ("Арматура",              ("size", "size_to")),
    "balka":                  ("Балка/Двутавр",         ("size", "size_to")),
    "vtulka":                 ("Втулка",                ("diametr_in", "diametr_out", "length")),
    "kvadrat":                ("Квадрат",               ("size", "size_to", "t_krug")),
    "krug":                   ("Круг/Пруток",           ("diametr", "diametr_to", "t_krug")),
    "lenta":                  ("Лента",                 ("thickness", "width")),
    "list":                   ("Лист/Плита",            ("thickness", "thickness_to", "width", "length", "ocink", "perf", "t_list")),
    "pokovka":                ("Поковка круглая",       ("diametr", "diametr_to")),
    "pokovka_pryamougolnaya": ("Поковка прямоугольная", ("thickness", "width", "length")),
    "pokovka_koltso":         ("Поковка кольцо",        ("diametr", "diametr_in")),
    "polosa":                 ("Полоса/Шина",           ("thickness", "width")),
    "provoloka":              ("Проволока",             ("size", "size_to")),
    "setka":                  ("Сетка",                 ("cell_w", "cell_h", "thickness_wire")),
    "truba":                  ("Труба круглая",         ("ocink", "diametr", "diametr_to", "thickness_wall", "thickness_wall_to", "t_truba")),
    "truba_profilnaya":       ("Труба профильная",      ("height", "width", "thickness_wall")),
    "ugolok":                 ("Уголок",                ("width", "height", "thickness_wall")),
    "shveller":               ("Швеллер стандартный",   ("size", "size_to")),
    "shveller_gnutyy":        ("Швеллер гнутый",        ("osnovanie", "polka", "thickness")),
    "tavr":                   ("Тавр",                  ("osnovanie", "polka", "thickness")),
    "shestigrannik":          ("Шестигранник",          ("size", "size_to", "t_krug")),
    "folga":                  ("Фольга",                ("thickness",)),
    "anod":                   ("Анод",                  ("thickness",)),
    "shina":                  ("Шина",                  ("thickness", "width")),
    "profil":                 ("Профиль",               ("height", "width", "thickness_wall")),
    "prutok":                 ("Пруток",                ("diametr",)),
    "plita":                  ("Плита",                 ("thickness", "width", "length")),
    "katanka":                ("Катанка",               ("diametr",)),
    "polikarbonat":           ("Поликарбонат",          ("thickness",)),
    "profnastil":             ("Профнастил",            ("thickness", "width", "length")),
    "rulon":                  ("Рулон",                 ("thickness", "width")),
    "al_profil":              ("Алюминиевый профиль",   ("code",)),
    "kanat":                  ("Канат",                 ("size", "gost")),
    "flyus":                  ("Флюс",                  ()),
    "chushka":                ("Чушка",                 ()),
    # Остальные значения из dropdown главной страницы (data-name), но в JS
    # show_inputs() для них отдельной ветки нет — попадают в дефолт ['size','size_to'].
    "rels":                   ("Рельс",                 ("size", "size_to")),
    "babbit":                 ("Баббит",                ("size", "size_to")),
    "drob":                   ("Дробь",                 ("size", "size_to")),
    "kabel":                  ("Кабель",                ("size", "size_to")),
    "katod":                  ("Катод",                 ("size", "size_to")),
    "ligatura":               ("Лигатура",              ("size", "size_to")),
    "metally":                ("Металлы",               ("size", "size_to")),
    "nelikvidy":              ("Неликвиды",             ("size", "size_to")),
    "ostalnoye":              ("Остальное",             ("size", "size_to")),
    "ferrosplavy":            ("Ферросплавы",           ("size", "size_to")),
    "polosobulb":             ("Полособульб",           ("size", "size_to")),
    "poluoval":               ("Полуовал",              ("size", "size_to")),
    "poroshok":               ("Порошок",               ("size", "size_to")),
    "pudra":                  ("Пудра",                 ("size", "size_to")),
    "granula":                ("Гранула",               ("size", "size_to")),
    "elektrod":               ("Электрод",              ("size", "size_to")),
    "pripoy":                 ("Припой",                ("size", "size_to")),
    "tsep":                   ("Цепь",                  ("size", "ocink")),
    "shpunt":                 ("Шпунт",                 ("size", "size_to")),
}

# --- /search_santeh: трубопроводная арматура ---
_SANTEH = {
    "otvod":                ("Отвод",                ("size", "pn", "t_gost", "thickness_wall")),
    "flanec":               ("Фланец",               ("t_gost", "du", "pn")),
    "troynik":              ("Тройник стандартный",  ("t_gost", "du", "thickness_wall", "pn")),
    "troynik_perekhodnoy":  ("Тройник переходной",   ("t_gost", "du", "du_2", "du_3", "thickness_wall", "pn")),
    "perehod":              ("Переход",              ("t_gost", "du", "du_2", "thickness_wall", "material", "pn")),
    "zaglushka":            ("Заглушка",             ("size", "pn", "t_gost")),
    "kran_sharovyy":        ("Кран шаровый",         ("kran", "du", "pn", "t_kran")),
    "klapan_zapornyy":      ("Клапан запорный",      ("size", "pn", "t_gost")),
    "klapan_obratnyy":      ("Клапан обратный",      ("size", "pn", "t_gost")),
    "zadvizhka":            ("Задвижка",             ("size", "pn", "t_gost", "t_kran")),
    "mufta":                ("Муфта",                ("size", "pn", "t_mufta", "t_gost")),
    "kompensator":          ("Компенсатор",          ("size", "t_gost", "pn")),
    "bochonok":             ("Бочонок",              ("t_gost", "du")),
    "sgon":                 ("Сгон",                 ("t_gost", "du", "long")),
    "rezba":                ("Резьба",               ("t_gost", "du")),
    "ugolnik":              ("Угольник",             ("size_1", "size_2", "t_gost", "pn")),
    "nippel":               ("Ниппель",              ("t_gost", "du", "du_2", "t_nippel")),
    "fiting":               ("Фитинг",               ("size", "t_gost", "pn", "t_fiting")),
    "kontrgajka":           ("Контргайка",           ("size", "t_gost")),
    "soyedinitel":          ("Соединитель",          ("size", "t_gost", "pn")),
    "waterfilter":          ("Водяной фильтр",       ("t_gost", "du", "pn")),
    "homut":                ("Хомут",                ("size", "diametr", "t_gost", "pn", "t_homut")),
    "zatvor":               ("Затвор",               ("size", "t_gost", "pn")),
    "ventil":               ("Вентиль",              ("size", "t_gost", "pn")),
    "shtutser":             ("Штуцер",               ("size", "t_gost", "pn")),
}

# --- /search_metiz: метизы ---
_METIZ = {
    "anker":      ("Анкер",        ("size", "length")),
    "bolt":       ("Болт",         ("size", "length", "ocink")),
    "vint":       ("Винт",         ("size", "length", "ocink")),
    "shpilka":    ("Шпилька",      ("size", "length", "ocink")),
    "samorez":    ("Саморез",      ("size", "length", "ocink")),
    "zaklepka":   ("Заклёпка",     ("size", "length", "ocink")),
    "shayba":     ("Шайба",        ("size",)),
    "gajka":      ("Гайка",        ("size",)),
    "gvozdi":     ("Гвозди",       ("size", "length", "ocink")),
    "shplint":    ("Шплинт",       ("size", "ocink")),
}


def _build_sections() -> dict[str, SectionInfo]:
    out: dict[str, SectionInfo] = {}
    for key, (label, params) in _METALL.items():
        out[key] = SectionInfo(key, label, "metall", params)
    for key, (label, params) in _SANTEH.items():
        out[key] = SectionInfo(key, label, "santeh", params)
    for key, (label, params) in _METIZ.items():
        out[key] = SectionInfo(key, label, "metiz", params)
    return out


SECTIONS: dict[str, SectionInfo] = _build_sections()


def get_section(key: str) -> SectionInfo | None:
    return SECTIONS.get(key)
