-- Скільки людей мають той самий ПІБ: статистика для company_persons_name_idx (0007).
-- Індекс частковий, а статистику виразу upper(name) PostgreSQL бере лише з повного індексу або
-- з CREATE STATISTICS. Без неї він вважає, що кожен ПІБ належить 0,5 % людей реєстру, і вже для
-- трьох ПІБ читає обидві таблиці ЄДР повністю (замір — docs/decisions.md, 26.12.2026).
CREATE STATISTICS company_persons_name_stats ON (upper(name)) FROM company_persons;
-- Перший збір — одразу. Далі статистику оновлює ANALYZE після кожного завантаження ЄДР.
ANALYZE company_persons;
