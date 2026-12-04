-- ЄДР, юридичні особи (docs/sources/edr.md). Пише лише riskua/ingest/edr.py.
-- Дати й суми розібрано з тексту реєстру; сирий текст складних полів лежить поруч, щоб розбір
-- можна було покращити без нового завантаження. Числа — numeric без меж: дивне значення
-- в реєстрі не має зупиняти завантаження всього набору.
CREATE TABLE companies (
    record                 bigint  PRIMARY KEY, -- RECORD: ідентифікатор суб'єкта в ЄДР
    edrpou                 text    NOT NULL,    -- до 8 цифр доповнено нулями зліва
    name                   text    NOT NULL,
    short_name             text,
    legal_form             text,                -- OPF
    state                  text,                -- STAN, як у реєстрі
    registered_on          date,
    authorized_capital     numeric,             -- грн
    terminated_on          date,
    terminated_info        text,                -- дата; номер запису; підстава
    termination_started_on date,
    termination_reason     text,
    bankruptcy_on          date,
    bankruptcy_state       text,
    -- Найновіший запис про облік у реєстрі платників податків (EXCHANGE_DATA).
    tax_registered_on      date,
    tax_deregistered_on    date
);

CREATE INDEX companies_edrpou_idx ON companies (edrpou);

-- Хто стоїть за компанією і з ким вона пов'язана. Попередники й правонаступники — теж тут:
-- це ті самі зв'язки «компанія — інший суб'єкт» з назвою і кодом.
CREATE TABLE company_persons (
    company_record bigint  NOT NULL,
    edrpou         text    NOT NULL,
    role           text    NOT NULL CHECK (role IN (
        'founder', 'beneficiary', 'signer', 'member', 'predecessor', 'assignee'
    )),
    name           text,    -- NULL: бенефіціара не вказано, причина — у raw
    code           text,    -- код ЄДРПОУ засновника-юрособи, попередника чи правонаступника
    position       text,    -- роль підписанта чи посада члена керівного органу
    country        text,    -- громадянство чи країна, як записано в реєстрі
    share_percent  numeric, -- частка бенефіціара, %
    contribution   numeric, -- внесок засновника, грн
    raw            text     -- запис реєстру як є
);

CREATE INDEX company_persons_edrpou_idx ON company_persons (edrpou);
