-- Реєстр осіб, які вчинили корупційні або пов'язані з корупцією правопорушення, НАЗК
-- (docs/sources/nazk.md, крок Д6б). Пише лише riskua/ingest/nazk.py. Таблиця підміняється
-- щотижня: записи з реєстру вилучають, і вилучений запис має зникнути й тут.
-- ПІБ і текстів правопорушення не зберігаємо: людину представляє відбиток ПІБ із секретним
-- ключем (riskua/db/person_key.py), юрособу — код.
CREATE TABLE nazk_records (
    record_id        bigint   NOT NULL, -- id запису реєстру
    person_key       text,              -- HMAC-SHA256 очищеного ПІБ людини; NULL — юрособа
    edrpou           text,              -- код юрособи; NULL — людина
    punishment_type  smallint NOT NULL, -- 0 — судове рішення, 1 — дисциплінарне стягнення
    articles         text,              -- назви статей кодексів через «; »
    decided_on       date,              -- дата рішення суду чи наказу про стягнення
    punishment_start date,
    court_name       text,
    -- Код області KATOTTG з назви суду (UA05 … UA80; Київ з областю — UA80, Крим із
    -- Севастополем — UA01); NULL — дисциплінарне стягнення, суд на всю країну чи не розібрано.
    court_region     text,
    case_number      text,
    CHECK ((person_key IS NULL) <> (edrpou IS NULL))
);

CREATE INDEX nazk_records_person_key_idx ON nazk_records (person_key);
CREATE INDEX nazk_records_edrpou_idx ON nazk_records (edrpou);
