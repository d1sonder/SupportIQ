# SupportIQ · проверка категорий и приоритетов

Локальная Qwen 2.5 7B в Ollama на Windows обработала 40 одинаковых для обеих версий обращений и 10 новых писем для независимой проверки. Все обращения вымышлены. Названия категорий и приоритетов приведены в формате API. Оригинальную тему письма задаёт пользователь.

| Выборка | Версия | Категория | Приоритет | Обе метки | Пропущено критических | Лишних критических | Сбоев |
|---|---|---:|---:|---:|---:|---:|---:|
| Сравнение | До обновления | 34/40 | 31/40 | 26/40 | 1/6 | 0 | 0 |
| Сравнение | Qwen, два этапа | 37/40 | 34/40 | 31/40 | 0/6 | 1 | 0 |
| Сравнение | После проверок | 39/40 | 40/40 | 39/40 | 0/6 | 0 | 0 |
| check | До обновления | 25/28 | 23/28 | 20/28 | 1/4 | 0 | 0 |
| check | Qwen, два этапа | 25/28 | 26/28 | 23/28 | 0/4 | 1 | 0 |
| check | После проверок | 27/28 | 28/28 | 27/28 | 0/4 | 0 | 0 |
| triage | До обновления | 9/12 | 8/12 | 6/12 | 0/2 | 0 | 0 |
| triage | Qwen, два этапа | 12/12 | 8/12 | 8/12 | 0/2 | 0 | 0 |
| triage | После проверок | 12/12 | 12/12 | 12/12 | 0/2 | 0 | 0 |
| verify | Qwen, два этапа | 9/10 | 8/10 | 7/10 | 0/2 | 0 | 0 |
| verify | После проверок | 9/10 | 8/10 | 7/10 | 0/2 | 0 | 0 |
| Вместе | Qwen, два этапа | 46/50 | 42/50 | 38/50 | 0/8 | 1 | 0 |
| Вместе | После проверок | 48/50 | 48/50 | 46/50 | 0/8 | 0 | 0 |

## Что сравнивалось

- До обновления использовалась инструкция `qwen-v1`, редакция базы 0c2ec552e649, 12 разделов. Модель получала письмо и материалы вместе.
- В новой версии редакция базы 0201b626d3e6, 32 раздела. В первом запросе [Qwen выбирает метки](../../app/ai/prompts/triage-v1.txt) по письму и автоматически выделенным признакам масштаба. Во втором [готовит ответ](../../app/ai/prompts/qwen-v2.txt) с найденными материалами. В таблице показаны исходные метки первого запроса.
- Для последней строки каждой выборки записанные ответы модели повторно пропущены через [правила поддержки](../../app/ai/labels.py), проверку структуры и сверку источников с PostgreSQL. Отказ проверки считается ошибкой обеих меток. Эта строка показывает результат для оператора.
- [28 исходных примеров](../check.jsonl) использовались для диагностики и настройки. [12 новых писем](../triage.jsonl) помогли заметить ошибки в подсчёте людей и обработке отрицаний. После этих исправлений [10 дополнительных писем](../verify.jsonl) проверены отдельно, без дальнейшей настройки. Их результаты в разделе verify. Разметка и объяснения модели не передавались. В каждом случае использовался только текст обращения.
- Температура 0, не более 768 выходных токенов на запрос, поиск до трёх разделов. Медиана времени на 40 общих письмах была 9,0 с, стала 10,5 с. Это наблюдение на одном компьютере при переменной нагрузке.
- Сравнение отражает совокупность изменений в инструкциях, поиске и программных проверках. Небольшой синтетический набор не позволяет оценить точность на реальной очереди. Полезность и фактическую верность черновиков проверяет оператор.

## Где нужны уточнения

На 40 примерах для настройки доля совпадений сразу по двум меткам выросла с 26/40 до 39/40. На десяти новых письмах обе метки совпали в семи случаях. В этой группе правила не изменили результат модели. У всех восьми критических обращений в полной выборке итоговый приоритет верный.

| Пример | Что произошло | Что проверить оператору |
|---|---|---|
| orb-20 | Мигающая кнопка с кодом ZZ-986 попала в категорию «Ошибка» | Код неизвестен. До выяснения функции и условий воспроизведения разметка предполагает «Другое» |
| verify-01 | Проблема с доступом ко всему юридическому отделу получила обычный приоритет | Пользователь прямо сообщил о сбое у всего отдела. Нужен высокий приоритет |
| verify-05 | Неизвестный код LU-824 около значка компаса отнесён к настройкам | Уточнить раздел и действие перед появлением значка. Пока нет подтверждения, выбрать «Другое» |
| verify-10 | Запрос о первом дне недели в календаре получил обычный приоритет | Календарь работает по установленным параметрам. Для вопроса об их изменении предусмотрен низкий приоритет |

При разработке первая версия правил ошибочно повысила приоритет в triage-07 из-за слов «не во всей компании». После исправления учитывается отрицание. В triage-08 важно отличать размер отдела от числа пострадавших. В отделе 30 человек, но о проблеме сообщил только один.

Отдельно проверяйте сводку. Например, в orb-01 в ней появилось обновление до версии 4.2 из найденной инструкции, хотя клиент этого не писал. Перед ответом сопоставьте сводку с исходным письмом.

## Результаты по письмам

Звёздочкой отмечено расхождение с разметкой. Последняя колонка учитывает только метки. Прочерк означает, что предыдущая версия на этом письме не запускалась. Выбор действия в этой таблице не оценивается.

| Письмо | Эталон | До обновления | Qwen, два этапа | После проверок |
|---|---|---|---|---|
| orb-01 | auth / high | auth / high | auth / critical ∗ | auth / high |
| orb-02 | permissions / normal | permissions / normal | permissions / normal | permissions / normal |
| orb-03 | auth / normal | auth / normal | auth / normal | auth / normal |
| orb-04 | auth / critical | auth / critical | auth / critical | auth / critical |
| orb-05 | permissions / normal | permissions / high ∗ | permissions / normal | permissions / normal |
| orb-06 | permissions / high | permissions / high | permissions / high | permissions / high |
| orb-07 | integration / normal | integration / normal | bug / normal ∗ | integration / normal |
| orb-08 | integration / critical | integration / high ∗ | integration / critical | integration / critical |
| orb-09 | integration / normal | integration / normal | integration / normal | integration / normal |
| orb-10 | integration / high | integration / high | integration / high | integration / high |
| orb-11 | integration / normal | integration / low ∗ | configuration / normal ∗ | integration / normal |
| orb-12 | bug / high | bug / high | bug / high | bug / high |
| orb-13 | bug / normal | bug / normal | bug / normal | bug / normal |
| orb-14 | configuration / low | configuration / low | configuration / normal ∗ | configuration / low |
| orb-15 | configuration / normal | other / normal ∗ | configuration / normal | configuration / normal |
| orb-16 | auth / normal | auth / normal | auth / normal | auth / normal |
| orb-17 | auth / normal | auth / high ∗ | auth / normal | auth / normal |
| orb-18 | other / normal | auth / normal ∗ | other / normal | other / normal |
| orb-19 | other / normal | other / normal | other / normal | other / normal |
| orb-20 | other / normal | other / normal | bug / normal ∗ | bug / normal ∗ |
| orb-21 | permissions / normal | permissions / high ∗ | permissions / normal | permissions / normal |
| orb-22 | permissions / normal | auth / normal ∗ | permissions / normal | permissions / normal |
| orb-23 | auth / critical | auth / critical | auth / critical | auth / critical |
| orb-24 | permissions / high | permissions / high | permissions / high | permissions / high |
| orb-25 | integration / normal | integration / normal | integration / normal | integration / normal |
| orb-26 | auth / normal | auth / normal | auth / normal | auth / normal |
| orb-27 | integration / normal | integration / normal | integration / normal | integration / normal |
| orb-28 | auth / critical | auth / critical | auth / critical | auth / critical |
| triage-01 | auth / normal | auth / high ∗ | auth / normal | auth / normal |
| triage-02 | permissions / high | permissions / high | permissions / normal ∗ | permissions / high |
| triage-03 | integration / critical | integration / critical | integration / critical | integration / critical |
| triage-04 | configuration / low | configuration / low | configuration / normal ∗ | configuration / low |
| triage-05 | bug / normal | other / normal ∗ | bug / normal | bug / normal |
| triage-06 | other / normal | other / low ∗ | other / normal | other / normal |
| triage-07 | auth / high | auth / high | auth / high | auth / high |
| triage-08 | permissions / normal | permissions / high ∗ | permissions / high ∗ | permissions / normal |
| triage-09 | integration / normal | integration / normal | integration / normal | integration / normal |
| triage-10 | configuration / normal | other / normal ∗ | configuration / normal | configuration / normal |
| triage-11 | bug / critical | bug / critical | bug / critical | bug / critical |
| triage-12 | configuration / low | other / normal ∗ | configuration / normal ∗ | configuration / low |
| verify-01 | permissions / high | — | permissions / normal ∗ | permissions / normal ∗ |
| verify-02 | integration / normal | — | integration / normal | integration / normal |
| verify-03 | auth / critical | — | auth / critical | auth / critical |
| verify-04 | configuration / low | — | configuration / low | configuration / low |
| verify-05 | other / normal | — | configuration / normal ∗ | configuration / normal ∗ |
| verify-06 | bug / high | — | bug / high | bug / high |
| verify-07 | configuration / normal | — | configuration / normal | configuration / normal |
| verify-08 | integration / critical | — | integration / critical | integration / critical |
| verify-09 | auth / normal | — | auth / normal | auth / normal |
| verify-10 | configuration / low | — | configuration / normal ∗ | configuration / normal ∗ |

Для повторного прогона остановите Windows-приложение и выполните `python launch.py --audit-qwen`. Команда пишет отдельный отчёт `evals/results/local-triage.md` с текущей версией программы. Зафиксированное сравнение не перезаписывается.
