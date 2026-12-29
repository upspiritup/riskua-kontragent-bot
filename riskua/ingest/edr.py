"""ЄДР, юридичні особи: UO.xml в UO.zip -> companies, company_persons і company_branches.

Опис файла — docs/sources/edr.md. XML на 3 ГБ у windows-1251 розбирається через expat просто
з архіву, без розпакування на диск: у пам'яті лише порція файла і поточний запис SUBJECT.
"""

from __future__ import annotations

import logging
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import IO
from xml.parsers import expat

from riskua.db.datasets import Table
from riskua.ingest.base import Dataset, Row, normalize_edrpou

log = logging.getLogger(__name__)

RECORD_TAG = "SUBJECT"
# Глибина запису: DATA/SUBJECT. Шляхи полів рахуються від SUBJECT.
RECORD_DEPTH = 2
CHUNK_BYTES = 1024 * 1024
# TAX_PAYER_TYPE: «Реєстр платників податків» і «Реєстр платників єдиного внеску».
TAX_REGISTER = "платників податків"
SSC_REGISTER = "єдиного внеску"
BENEFICIARY_ABSENT = "причина відсутності"

DATE_PATTERN = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
# Код юрособи — рівно 8 цифр окремо: 10 цифр — податковий номер людини, а 8 цифр із комою
# далі — сума внеску.
CODE_PATTERN = re.compile(r"(?<![\d.,])\d{8}(?![\d]|[.,]\d)")
# Формати — за першим повним завантаженням (docs/sources/edr.md, «Як записано осіб»):
# засновник «…; розмір частки - 1000,00 грн.», бенефіціар «…; відсоток частки - 25.5» або
# «…; відсоток частки (непрямий вплив) - 25.5»; юрособа-засновник — «резиденство:» (так у реєстрі).
NUMBER = r"(\d[\d\s]*(?:[.,]\d+)?)"
SHARE_PATTERN = re.compile(rf"відсоток частки[^;\d]*-\s*{NUMBER}", re.IGNORECASE)
CONTRIBUTION_PATTERN = re.compile(rf"розмір (?:частки|внеску)\D*?{NUMBER}", re.IGNORECASE)
COUNTRY_PATTERN = re.compile(
    r"(?:громадянство|резиденство|резидентство|країна[^:;]*):\s*([^;]+)", re.IGNORECASE
)

COMPANIES = Table.of(
    "companies",
    "record edrpou name short_name legal_form state registered_on authorized_capital"
    " terminated_on terminated_info termination_started_on termination_reason"
    " bankruptcy_on bankruptcy_state tax_registered_on tax_deregistered_on"
    " creditor_claims_until termination_cancelled_on managing_body_code managing_body_name"
    " ssc_registered_on ssc_deregistered_on",
)
PERSONS = Table.of(
    "company_persons",
    "company_record edrpou role name code position country share_percent contribution raw",
)
# Поле запису -> роль: вільний текст, який розбирає parse_person.
TEXT_ROLES = (
    ("FOUNDERS/FOUNDER", "founder"),
    ("BENEFICIARIES/BENEFICIARY", "beneficiary"),
    ("SIGNERS/SIGNER", "signer"),
    ("MEMBERS/MEMBER", "member"),
)
BRANCHES = Table.of("company_branches", "company_record edrpou code name created_on")
# Група з полями NAME і CODE -> роль.
LINK_ROLES = (("PREDECESSORS/PREDECESSOR", "predecessor"), ("ASSIGNEES/ASSIGNEE", "assignee"))

type Person = tuple[str | None, str | None, str | None, str | None, Decimal | None, Decimal | None]


@dataclass(slots=True)
class Subject:
    """Один запис SUBJECT: значення листків за шляхом і групи полів (дочірні елементи)."""

    leaves: dict[str, list[str]] = field(default_factory=dict)
    groups: dict[str, list[dict[str, str]]] = field(default_factory=dict)

    def first(self, path: str) -> str | None:
        """Перше непорожнє значення поля або None."""
        return next((value for value in self.leaves.get(path, ()) if value), None)

    def group(self, path: str) -> dict[str, str]:
        """Перша група полів (наприклад, TERMINATION_STARTED_INFO) або порожня."""
        return next(iter(self.groups.get(path, ())), {})


class _SubjectReader:
    """Обробники expat: збирають поточний SUBJECT, готові записи кладуть у ready."""

    def __init__(self) -> None:
        self.ready: list[Subject] = []
        self.subject = Subject()
        self.path: list[str] = []
        self.children: list[dict[str, str]] = []
        self.text: list[str] = []

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        if len(self.path) == RECORD_DEPTH - 1 and tag == RECORD_TAG:
            self.subject = Subject()
        self.path.append(tag)
        self.children.append({})
        self.text = []

    def chars(self, data: str) -> None:
        self.text.append(data)

    def end(self, tag: str) -> None:
        children = self.children.pop()
        key = "/".join(self.path[RECORD_DEPTH:])
        self.path.pop()
        if len(self.path) < RECORD_DEPTH:
            # Кінець SUBJECT — запис готовий; кінець кореня DATA нічого не дає.
            if tag == RECORD_TAG:
                self.ready.append(self.subject)
        elif children:
            self.subject.groups.setdefault(key, []).append(children)
        else:
            value = "".join(self.text).strip()
            self.subject.leaves.setdefault(key, []).append(value)
            self.children[-1][tag] = value
        self.text = []


def parse_date(text: str | None) -> date | None:
    """Перша дата дд.мм.рррр у тексті, як у REGISTRATION чи TERMINATED_INFO."""
    match = DATE_PATTERN.search(text or "")
    if match is None:
        return None
    try:
        return date(int(match[3]), int(match[2]), int(match[1]))
    except ValueError:
        return None


def parse_amount(text: str | None) -> Decimal | None:
    """Сума на кшталт «1 000,00» -> Decimal; нерозбірне — None."""
    cleaned = re.sub(r"\s", "", text or "").replace(",", ".")
    try:
        return Decimal(cleaned) if cleaned else None
    except InvalidOperation:
        return None


def parse_person(role: str, raw: str) -> Person:
    """Вільний текст запису -> ім'я чи назва, код, посада, країна, частка, внесок.

    Формати — docs/sources/edr.md. Розбір найкращий з можливих: що не розпізналося — None,
    а повний текст однаково лежить у raw.
    """
    if role == "signer":
        # «ПІБ; дата; (обмеження) - роль»: дефіс трапляється і в прізвищах, тож роль — після
        # останнього « - »; ім'я — до першої «;», дата й обмеження лишаються лише в raw.
        signer, separator, title = raw.rpartition(" - ")
        if not separator:
            signer, title = raw, ""
        signer = signer.split(";")[0].strip()
        return (signer or None, None, title.strip() or None, None, None, None)
    parts = [part.strip() for part in raw.split(";")]
    name: str | None = parts[0]
    if role == "beneficiary" and parts[0].lower().startswith(BENEFICIARY_ABSENT):
        name = None
    code = CODE_PATTERN.search(";".join(parts[1:])) if role == "founder" else None
    position = parts[1] if role == "member" and len(parts) > 1 else None
    country = COUNTRY_PATTERN.search(raw)
    share = SHARE_PATTERN.search(raw) if role == "beneficiary" else None
    contribution = CONTRIBUTION_PATTERN.search(raw) if role == "founder" else None
    return (
        name or None,
        code[0] if code else None,
        position or None,
        country[1].strip() if country else None,
        parse_amount(share[1]) if share else None,
        parse_amount(contribution[1]) if contribution else None,
    )


def latest_registration(subject: Subject, register: str) -> dict[str, str]:
    """Найновіший запис обліку юрособи (не філії) в реєстрі ДПС або порожній."""
    answers = [
        answer
        for answer in subject.groups.get("EXCHANGE_DATA/EXCHANGE_ANSWER", ())
        if register in answer.get("TAX_PAYER_TYPE", "").lower()
    ]
    return max(answers, key=lambda a: parse_date(a.get("START_DATE")) or date.min, default={})


def company_row(subject: Subject, record: int, edrpou: str) -> tuple[object, ...]:
    """Рядок companies у порядку COMPANIES.columns."""
    terminated = subject.first("TERMINATED_INFO")
    termination = subject.group("TERMINATION_STARTED_INFO")
    bankruptcy = subject.group("BANKRUPTCY_READJUSTMENT_INFO")
    managing = subject.group("EXECUTIVE_POWER")
    tax = latest_registration(subject, TAX_REGISTER)
    ssc = latest_registration(subject, SSC_REGISTER)
    return (
        record,
        edrpou,
        subject.first("NAME") or "",
        subject.first("SHORT_NAME"),
        subject.first("OPF"),
        subject.first("STAN"),
        parse_date(subject.first("REGISTRATION")),
        parse_amount(subject.first("AUTHORIZED_CAPITAL")),
        parse_date(terminated),
        terminated,
        parse_date(termination.get("OP_DATE")),
        termination.get("REASON") or None,
        parse_date(bankruptcy.get("OP_DATE")),
        bankruptcy.get("SBJ_STATE") or None,
        parse_date(tax.get("START_DATE")),
        parse_date(tax.get("END_DATE")),
        parse_date(termination.get("CREDITOR_REQ_END_DATE")),
        parse_date(subject.first("TERMINATION_CANCEL_INFO")),
        managing.get("CODE") or None,
        managing.get("NAME") or None,
        parse_date(ssc.get("START_DATE")),
        parse_date(ssc.get("END_DATE")),
    )


def subject_rows(subject: Subject) -> Iterator[Row]:
    """Рядки всіх таблиць з одного запису; запис без коду чи RECORD пропускається."""
    edrpou = normalize_edrpou(subject.first("EDRPOU"))
    record = subject.first("RECORD") or ""
    if edrpou is None or not record.isdigit():
        return
    key = (int(record), edrpou)
    yield COMPANIES.name, company_row(subject, *key)
    for path, role in TEXT_ROLES:
        for raw in filter(None, subject.leaves.get(path, ())):
            yield PERSONS.name, (*key, role, *parse_person(role, raw), raw)
    for path, role in LINK_ROLES:
        for link in subject.groups.get(path, ()):
            code = normalize_edrpou(link.get("CODE"))
            values = (link.get("NAME") or None, code, None, None, None, None, None)
            yield PERSONS.name, (*key, role, *values)
    for branch in subject.groups.get("BRANCHES/BRANCH", ()):
        code = normalize_edrpou(branch.get("CODE"))
        created = parse_date(branch.get("CREATE_DATE"))
        yield BRANCHES.name, (*key, code, branch.get("NAME") or None, created)


def parse_xml(stream: IO[bytes]) -> Iterator[Row]:
    """XML потоком: після кожної порції віддає рядки записів, що в ній закінчилися."""
    reader = _SubjectReader()
    parser = expat.ParserCreate()
    # Зовнішні сутності expat і так не вантажить; параметричні сутності DTD теж не потрібні.
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.buffer_text = True
    parser.StartElementHandler = reader.start
    parser.EndElementHandler = reader.end
    parser.CharacterDataHandler = reader.chars
    subjects = skipped = 0
    final = False
    while not final:
        chunk = stream.read(CHUNK_BYTES)
        final = not chunk
        parser.Parse(chunk, final)
        for subject in reader.ready:
            rows = list(subject_rows(subject))
            subjects, skipped = subjects + 1, skipped + (not rows)
            yield from rows
        reader.ready.clear()
    log.info("edr_parsed", extra={"subjects": subjects, "skipped": skipped})


def parse_archive(path: Path) -> Iterator[Row]:
    """UO.zip -> рядки; XML читається просто з архіву."""
    with zipfile.ZipFile(path) as archive:
        members = [info for info in archive.infolist() if info.filename.lower().endswith(".xml")]
        if len(members) != 1:
            raise ValueError(f"expected one XML in {path.name}, found {len(members)}")
        with archive.open(members[0]) as stream:
            yield from parse_xml(stream)


EDR = Dataset(
    key="edr",
    package_id="03cc1239-3988-4451-aa0d-aadb77448714",
    resource_name="UO.zip",
    tables=(COMPANIES, PERSONS, BRANCHES),
    parse=parse_archive,
)
