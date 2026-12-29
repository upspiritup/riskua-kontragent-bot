-- Фінансова звітність підприємств, Держстат (docs/sources/finstat.md, крок Д5). Пише лише
-- riskua/ingest/finstat.py. Рядок — один поданий звіт однієї з чотирьох форм: виправлений звіт
-- приходить окремим файлом і стає окремим рядком, останній вибирають факти. Таблиця
-- накопичується (docs/decisions.md, 29.12.2026): data.gov.ua тримає лише подане в поточному
-- році, тож завантаження додає звіти, яких ще немає, і нічого не видаляє.
-- Суми — тисячі гривень, як у звіті: у повних формах цілі, у малих — з одним знаком після
-- коми. Неправдоподібні значення (гривні замість тисяч) лишаються як є.
-- Керівника, бухгалтера й телефон зі звіту не зберігаємо: керівника дає ЄДР.
CREATE TABLE finstat_reports (
    edrpou              text     NOT NULL, -- TIN; до 8 цифр доповнено нулями
    report_year         smallint NOT NULL, -- PERIOD_YEAR: звітний рік
    -- S0100115 (ф. 1, баланс), S0100215 (ф. 2, фінрезультати), S0110014 (мале підприємство),
    -- S0111007 (мікропідприємство)
    form                text     NOT NULL,
    file_name           text     NOT NULL, -- ім'я XML в архіві форми
    filed_at            timestamptz,       -- дата й час подання з імені файла (київський час)
    document_number     integer,           -- C_DOC_CNT: номер документа у звітному періоді
    filled_on           date,              -- D_FILL: дата заповнення
    kved                text,              -- FIRM_KVED: основний вид діяльності, як у звіті
    kved_name           text,              -- FIRM_KVEDNM
    legal_form_code     text,              -- FIRM_OPFCD: код КОПФГ
    address             text,              -- FIRM_ADR
    katottg             text,              -- KATOTTG
    employees           numeric,           -- N3 (ф. 1) чи S_CH (мала, мікро): середня кількість
    assets_start        numeric,           -- рядок 1300 «Баланс» на початок року
    assets_end          numeric,           -- 1300 на кінець року
    equity_start        numeric,           -- 1495 «Власний капітал» на початок року
    equity_end          numeric,           -- 1495 на кінець року
    revenue             numeric,           -- 2000 «Чистий дохід» за звітний рік
    revenue_previous    numeric,           -- 2000 за попередній рік
    net_result          numeric,           -- чистий прибуток (+) чи збиток (−) за звітний рік
    net_result_previous numeric            -- те саме за попередній рік
);

-- Той самий звіт у наступному завантаженні не додається вдруге.
CREATE UNIQUE INDEX finstat_reports_file_idx ON finstat_reports (form, file_name);
CREATE INDEX finstat_reports_edrpou_idx ON finstat_reports (edrpou, report_year);
