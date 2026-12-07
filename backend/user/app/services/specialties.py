"""Test/reference catalog: user-supplied Army table plus existing application codes.

The four groups and position mappings support demo formation, not certification
of current official specialty codes or professional qualifications.
"""

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Specialty:
    code: str
    name: str
    position: str
    category: str
    branch: str | None


POSITION_SPECIALTIES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "행정병": (("3111101",), ("311102",)),
    "병기취급병": (("222101",), ("222102",)),
    "통신병": (("171101",), ("171102", "171104", "171106")),
    "의무병": (("411101",), ("411102", "411103", "411104", "411105", "411106")),
    "운전병": (("241102",), ("241103", "241104", "231101")),
    "보급병": (("231101",), ("231103", "231104", "231105")),
}
SUPPORT_REFERENCE = tuple(
    Specialty(code, position, position,
              "행정병과" if position == "행정병" else "특수병과" if position == "의무병" else "기술병과",
              None)
    for position, groups in POSITION_SPECIALTIES.items()
    for code in groups[0] + groups[1]
)
ARMY_REFERENCE = tuple(Specialty(code, name, position, category, "육군") for code, name, position, category in (
    ("1111", "소총", "소총수", "전투병과"),
    ("1112", "M60기관총", "기관총사수", "전투병과"),
    ("1113", "50MG기관총", "기관총사수", "전투병과"),
    ("1114", "60미리박격포", "박격포병", "전투병과"),
    ("1119", "전투정찰", "전투정찰병", "전투병과"),
    ("1121", "57미리무반동총", "대전차화기병", "전투병과"),
    ("1122", "90미리무반동총", "대전차화기병", "전투병과"),
    ("1123", "106미리무반동총", "대전차화기병", "전투병과"),
    ("1124", "81미리박격포", "박격포병", "전투병과"),
    ("1125", "4.2인치박격포", "박격포병", "전투병과"),
    ("1126", "대전차유도탄", "대전차화기병", "전투병과"),
    ("1127", "고속유탄기관총", "기관총사수", "전투병과"),
    ("1131", "특전정작", "특전요원", "전투병과"),
    ("1132", "특전폭파", "특전요원", "전투병과"),
    ("1133", "특전통신", "특전통신병", "기술병과"),
    ("1134", "특전화기", "특전요원", "전투병과"),
    ("1135", "낙하산 정비", "낙하산정비병", "기술병과"),
    ("1136", "특전의무", "특전의무병", "특수병과"),
    ("1211", "K1전차조종수", "전차조종수", "전투병과"),
    ("1212", "K1전차포수", "전차포수", "전투병과"),
    ("1213", "M48전차조종수", "전차조종수", "전투병과"),
    ("1214", "M48전차포수", "전차포수", "전투병과"),
    ("1215", "M47전차조종수", "전차조종수", "전투병과"),
    ("1216", "M47전차포수", "전차포수", "전투병과"),
    ("1221", "K1전차정비", "전차정비병", "기술병과"),
    ("1222", "K1전차포탑정비", "전차정비병", "기술병과"),
    ("1223", "M47/M48계열전차정비", "전차정비병", "기술병과"),
    ("1224", "M47/M48계열전차포탑정비", "전차정비병", "기술병과"),
    ("1225", "전차통신정비", "전차통신병", "기술병과"),
    ("1231", "장갑차승무", "장갑차승무원", "전투병과"),
    ("1232", "장갑차정비", "장갑차정비병", "기술병과"),
    ("1311", "105미리견인포병", "포병", "전투병과"),
    ("1312", "155미리견인포병", "포병", "전투병과"),
    ("1313", "155미리/175미리자주포병", "포병", "전투병과"),
    ("1314", "8인치자주/견인포병", "포병", "전투병과"),
    ("1315", "자주포병/조종수", "포병운전병", "기술병과"),
    ("1316", "견인포화포정비", "포병정비병", "기술병과"),
    ("1317", "자주포화포/장갑정비", "포병정비병", "기술병과"),
    ("1321", "다련장운용/정비", "로켓포병", "전투병과"),
    ("1322", "어네스트존운용/정비", "로켓포병", "전투병과"),
    ("1323", "현무발사대운용/정비", "로켓포병", "전투병과"),
    ("1324", "현무사통장비운용/정비", "포병사격지휘병", "기술병과"),
    ("1325", "M/A운용/정비", "포병정비병", "기술병과"),
    ("1330", "M/A사격/전산", "포병사격지휘병", "기술병과"),
    ("1331", "야포정보작전", "포병정보병", "전투병과"),
    ("1332", "105미리사격지휘", "포병사격지휘병", "기술병과"),
    ("1333", "155미리사격지휘", "포병사격지휘병", "기술병과"),
    ("1334", "8인치/175미리사격지휘", "포병사격지휘병", "기술병과"),
    ("1335", "로켓포사지", "포병측지병", "기술병과"),
    ("1336", "음향", "표적탐지병", "기술병과"),
    ("1337", "포병측지", "포병측지병", "기술병과"),
    ("1338", "표적레이더", "표적탐지병", "기술병과"),
    ("1339", "자동측지운용/정비", "포병측지병", "기술병과"),
    ("1411", "경포운용/정비", "방공운용병", "전투병과"),
    ("1412", "발칸포운용", "방공운용병", "전투병과"),
    ("1413", "오리콘포운용", "방공운용병", "전투병과"),
    ("1414", "비호운용", "방공운용병", "전투병과"),
    ("1415", "방공작전통제", "방공통제병", "전투병과"),
    ("1416", "발칸포정비", "방공정비병", "기술병과"),
    ("1417", "오리콘포정비", "방공정비병", "기술병과"),
    ("1418", "비호정비", "방공정비병", "기술병과"),
    ("1421", "휴대용유도탄운용", "방공운용병", "전투병과"),
    ("1422", "천마운용", "방공운용병", "전투병과"),
    ("1423", "저고도레이더운용", "방공통제병", "전투병과"),
    ("1424", "휴대용유도탄정비", "방공정비병", "기술병과"),
    ("1425", "천마정비", "방공정비병", "기술병과"),
    ("1426", "저고도레이더정비", "방공정비병", "기술병과"),
    ("1511", "전투정보", "정보병", "전투병과"),
    ("1512", "심리전", "심리전병", "행정병과"),
    ("1513", "특수정보", "정보병", "전투병과"),
    ("1514", "정찰", "정찰병", "전투병과"),
    ("1521", "특수통신정보", "정보통신병", "기술병과"),
    ("1523", "EA운용", "정보장비운용병", "기술병과"),
    ("1531", "영상정보", "정보장비운용병", "기술병과"),
    ("1532", "무인항공정찰기운용", "무인항공정찰병", "기술병과"),
    ("1533", "감시장비운용", "정보장비운용병", "기술병과"),
    ("1541", "보안", "보안병", "행정병과"),
))
for specialty in ARMY_REFERENCE:
    primary, alternate = POSITION_SPECIALTIES.get(specialty.position, ((), ()))
    POSITION_SPECIALTIES[specialty.position] = (primary + (specialty.code,), alternate)

SPECIALTY_CATALOG = {item.code: item for item in (*SUPPORT_REFERENCE, *ARMY_REFERENCE)}

TEST_POSITION_SPECIALTIES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    position: ((), ()) for position in ("보병", "기갑", "야포", "방공", "정보", "소총수")
}
TEST_SUPPORT_POSITIONS = {
    "행정병": "보병",
    "병기취급병": "기갑",
    "통신병": "정보",
    "의무병": "보병",
    "운전병": "기갑",
    "보급병": "야포",
}


def _test_position(specialty: Specialty) -> str:
    if specialty.branch == "육군":
        if specialty.code.startswith("11"):
            return "소총수" if specialty.name.endswith("총") else "보병"
        return {
            "12": "기갑",
            "13": "야포",
            "14": "방공",
            "15": "정보",
        }[specialty.code[:2]]
    return TEST_SUPPORT_POSITIONS[specialty.position]


def _with_test_position(specialty: Specialty, position: str) -> Specialty:
    return Specialty(specialty.code, specialty.name, position, specialty.category, specialty.branch)


def _test_specialty_codes(position: str) -> tuple[str, ...]:
    return tuple(
        specialty.code
        for specialty in (*SUPPORT_REFERENCE, *ARMY_REFERENCE)
        if _test_position(specialty) == position
    )


for _position in TEST_POSITION_SPECIALTIES:
    _primary = _test_specialty_codes(_position)
    if _position == "보병":
        _alternate = _test_specialty_codes("소총수")
    elif _position == "소총수":
        _alternate = _test_specialty_codes("보병")
    else:
        _alternate = ()
    TEST_POSITION_SPECIALTIES[_position] = (_primary, _alternate)


def specialty_metadata(code: str | None) -> dict[str, str | None]:
    item = SPECIALTY_CATALOG.get(code or "")
    return {"specialty_name": item.name if item else None,
            "specialty_category": item.category if item else None}


def catalog_options() -> list[dict[str, str | None]]:
    return [asdict(item) for item in SPECIALTY_CATALOG.values()]


def demo_specialty(number: int, branch: str) -> Specialty:
    """Return a real code with a simplified, test-only formation position."""
    scenario, variant = divmod(number - 1, 5)
    if branch == "육군":
        if variant == 0 or (variant == 4 and scenario in {12, 13, 16, 20, 22, 23}):
            position = "소총수"
        elif variant == 4 and scenario < 12 or (variant == 4 and scenario == 14):
            position = "보병"
        else:
            position = ("기갑", "야포", "방공", "정보")[(scenario - 15) % 4]
        pool = [item for item in ARMY_REFERENCE if _test_position(item) == position]
        specialty = pool[scenario % len(pool)]
        return _with_test_position(specialty, position)

    if variant == 1 and scenario < 14:
        position = "보병"
        pool = [item for item in SUPPORT_REFERENCE if _test_position(item) == position]
        specialty = pool[scenario % len(pool)]
        return _with_test_position(specialty, position)

    specialty = SUPPORT_REFERENCE[(scenario * 3 + variant - 1) % len(SUPPORT_REFERENCE)]
    return _with_test_position(specialty, _test_position(specialty))
