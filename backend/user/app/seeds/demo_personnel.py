"""Explicit fictional military careers for the eight document-review examples."""

from datetime import date


# These are demonstration personnel facts, not facts extracted from the PDF.
# PDF employment titles (police/fire service, for example) remain untouched.
APPLICATION_PEOPLE = (
    ('DEMO-HONG-ILLNESS', '20-DEMO1001', '홍길동', '2020-07-01', '2022-01-01'),
    ('DEMO-HONG-EXAM', '21-DEMO1002', '홍진호', '2021-07-01', '2023-01-01'),
    ('DEMO-KANG-POLICE', '17-DEMO1003', '강현우', '2017-04-01', '2019-01-01'),
    ('DEMO-CHOI-FIRE', '18-DEMO1004', '최도윤', '2018-04-01', '2020-01-01'),
    ('DEMO-HAN-BASIC', '18-DEMO1005', '한승민', '2018-04-01', '2020-01-01'),
    ('DEMO-YOON-TEACHER', '17-DEMO1006', '윤지훈', '2017-04-01', '2019-01-01'),
    ('DEMO-SEO-ILLNESS', '16-DEMO1007', '서태경', '2016-04-01', '2018-01-01'),
    ('DEMO-PARK-LEAVE', '18-DEMO1008', '박준서', '2018-04-01', '2020-01-01'),
)
RETIRED_SCENARIOS = frozenset({15, 21})
RETIRED_PERSON_NAMES = {
    f'TEST-{scenario * 5 + variant + 1:04d}': f'가상{label}{variant + 1}'
    for scenario, label in ((15, '연기반려'), (21, '국외보류'))
    for variant in range(5)
}


def profile(person_id: str, today: date) -> dict:
    spec = next(item for item in APPLICATION_PEOPLE if item[1] == person_id)
    enlisted, discharged = date.fromisoformat(spec[3]), date.fromisoformat(spec[4])
    if int(person_id[:2]) != enlisted.year % 100 or not enlisted < discharged <= today:
        raise ValueError('신청 예시 군번과 복무 날짜가 일치하지 않습니다.')
    return {'branch': '육군', 'rank': '병장', 'discharge_date': discharged,
            'service_year': today.year - discharged.year}
