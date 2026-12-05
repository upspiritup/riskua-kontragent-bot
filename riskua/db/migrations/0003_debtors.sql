-- Єдиний реєстр боржників, лише юридичні особи (docs/sources/debtors.md). Пише лише
-- riskua/ingest/debtors.py. Боржників-людей не зберігаємо (архітектура, незмінне правило 8),
-- ПІБ, телефонів і пошти виконавця теж немає. Дат і сум боргу в наборі немає: запис означає
-- відкрите виконавче провадження. Текстові колонки без NOT NULL: порожнє поле в реєстрі не має
-- зупиняти завантаження всього набору.
CREATE TABLE debtor_records (
    edrpou             text NOT NULL, -- DEBTOR_CODE; до 8 цифр доповнено нулями зліва
    debtor_name        text,          -- DEBTOR_NAME: назва юрособи, як у реєстрі
    proceeding_number  text,          -- VP_ORDERNUM: номер виконавчого провадження
    category           text,          -- VD_CAT: категорія стягнення
    enforcement_office text,          -- ORG_NAME: відділ ДВС або приватний виконавець
    publisher          text           -- PUBLISHER: хто видав виконавчий документ
);

CREATE INDEX debtor_records_edrpou_idx ON debtor_records (edrpou);
