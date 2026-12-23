-- Поля ЄДР, які є у файлі, але досі не завантажувалися (docs/dossier.md, крок Д2). Пише лише
-- riskua/ingest/edr.py. Колонки порожні, доки не завантажиться наступний файл ЄДР; додавання
-- колонки без значення за замовчуванням не переписує таблицю.
ALTER TABLE companies
    ADD COLUMN creditor_claims_until    date, -- TERMINATION_STARTED_INFO/CREDITOR_REQ_END_DATE
    ADD COLUMN termination_cancelled_on date, -- TERMINATION_CANCEL_INFO: припинення скасовано
    ADD COLUMN managing_body_code       text, -- EXECUTIVE_POWER/CODE: орган управління, як у реєстрі
    ADD COLUMN managing_body_name       text, -- EXECUTIVE_POWER/NAME
    -- Найновіший запис про облік у реєстрі платників єдиного внеску (EXCHANGE_DATA).
    ADD COLUMN ssc_registered_on        date,
    ADD COLUMN ssc_deregistered_on      date;

-- Відокремлені підрозділи (BRANCHES): код підрозділу веде до головної юрособи.
CREATE TABLE company_branches (
    company_record bigint NOT NULL, -- RECORD головної юрособи
    edrpou         text   NOT NULL, -- код головної юрособи
    code           text,            -- CODE: код підрозділу; до 8 цифр доповнено нулями
    name           text,
    created_on     date             -- CREATE_DATE
);

CREATE INDEX company_branches_code_idx ON company_branches (code);
CREATE INDEX company_branches_record_idx ON company_branches (company_record);
