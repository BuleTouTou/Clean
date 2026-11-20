"""Name variants for showing dictionary candidates during review."""
import re
import unicodedata

_DISTRICTS = frozenset("东城 西城 朝阳 海淀 丰台 石景山 门头沟 房山 通州 顺义 昌平 大兴 怀柔 平谷 密云 延庆".split())
_FORMER_DISTRICTS = {"宣武": "西城", "崇文": "东城"}
_DISTRICT_SUFFIX = re.compile(r"\(([^()]*)\)$")


def district_label(value):
    text = "".join(unicodedata.normalize("NFKC", str(value or "")).split())
    text = text.removeprefix("北京").removeprefix("市")
    if text in {"环京", "环京线"}:
        return "环京线"
    name = text.removesuffix("区").removesuffix("县")
    name = _FORMER_DISTRICTS.get(name, name)
    return name + "区" if name in _DISTRICTS else ""


def review_name(value, district=""):
    text = "".join(unicodedata.normalize("NFKC", str(value or "")).split())
    suffix = _DISTRICT_SUFFIX.search(text)
    if suffix and district_label(suffix[1]) and district_label(suffix[1]) == district:
        text = text[:suffix.start()]
    core = text.removesuffix("小区")
    return core if len(core) >= 3 else ""
