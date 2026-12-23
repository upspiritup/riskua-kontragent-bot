-- Інші компанії людини за ПІБ (docs/dossier.md, крок Д4). Регістр у реєстрі різний: великими
-- літерами записано 92 % засновників, 74 % керівників і лише 48 % бенефіціарів (сервер,
-- 23.12.2026), тож індекс — за upper(name), і запит riskua/db/lookup.py порівнює так само.
-- Лише люди в ролях, які шукає перевірка: ≈ 6,2 млн рядків із 6,7 млн.
CREATE INDEX company_persons_name_idx ON company_persons (upper(name))
    WHERE code IS NULL AND role IN ('signer', 'founder', 'beneficiary');
