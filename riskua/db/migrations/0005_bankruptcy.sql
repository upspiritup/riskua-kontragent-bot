-- Відомості про справи про банкрутство ДСА, лише юридичні особи (docs/sources/bankruptcy.md).
-- Пише лише riskua/ingest/bankruptcy.py. Оголошень щодо фізичних осіб (неплатоспроможність) не
-- зберігаємо (архітектура, незмінне правило 8). Рядок — оголошення у справі; у справи їх кілька:
-- відкриття провадження, санація, визнання банкрутом, аукціони. Оголошення про закриття справи
-- в наборі немає. Дата буває порожньою, тож без NOT NULL, як і текстові колонки: порожнє поле
-- не має зупиняти завантаження всього набору.
CREATE TABLE bankruptcy_notices (
    edrpou        text NOT NULL, -- firm_edrpou; до 8 цифр доповнено нулями зліва
    notice_date   date,          -- date: дата оголошення
    firm_name     text,          -- firm_name: назва боржника, як у файлі
    notice_number text,          -- number: номер оголошення
    notice_type   text,          -- type: вид оголошення, як у файлі (12 видів)
    case_number   text,          -- case_number: номер справи
    court_name    text           -- court_name: господарський суд
);

CREATE INDEX bankruptcy_notices_edrpou_idx ON bankruptcy_notices (edrpou);
