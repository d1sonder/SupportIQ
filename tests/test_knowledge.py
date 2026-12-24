import pytest

from app.knowledge import catalog, index_documents, query_parts, search


@pytest.fixture
def library():
    index_documents()
    return catalog()


def test_library_is_stable(library):
    by_id = {h.id: h.digest for h in library}
    assert len(by_id) == len(library) >= 32
    assert "private-only" not in by_id
    assert all(200 < len(h.body) <= 1200 for h in library)
    assert all("FORBIDDEN_CANARY" not in h.body for h in library)
    index_documents()
    assert {h.id: h.digest for h in catalog()} == by_id


@pytest.mark.parametrize(
    "query, expected",
    [
        ("SSO снова возвращает на форму входа", "auth-sso-loop"),
        ("Учётная запись заблокирована", "auth-locked"),
        ("У проекта пропало приглашение, проект не виден", "project-visibility"),
        ("Не могу выгрузить отчёт, хотя просмотр доступен", "report-actions"),
        ("API сообщает 429", "api-rate-limit"),
        ("На запрос получаем 503", "api-unavailable"),
        ("Сервис вернул 504 для списка из 200 записей", "api-timeout"),
        ("Веб-хук, неверная подпись получателя", "webhook-signature"),
        ("Дубли событий в CRM, повторная доставка webhook", "webhook-duplicates"),
        ("Частичный импорт CSV, отклонённые строки", "csv-partial"),
        ("Обязательное поле пустое, сопоставление столбцов CSV", "csv-columns"),
        ("Уведомление повторяется несколько раз", "notification-duplicates"),
        ("Белый экран в браузере", "blank-page"),
        ("Поменять язык интерфейса", "language"),
        ("Как установить часовой пояс?", "timezone"),
        ("Пустой отчёт, нет строк", "report-empty"),
    ],
)
def test_instructions(library, query, expected):
    hits = search(query)
    assert len(hits) <= 3
    assert expected in [h.id for h in hits]


def test_filtering(library):
    assert search("Срочно, помогите! Не работает.") == []
    assert search("Не работает авторизация, код QQ-999") == []
    assert query_parts("150 сотрудников сообщили об ошибке 401")[0] == ["401"]
    assert search("У всех 150 сотрудников ошибка 401")[0].id == "auth-v42-s32"
    assert search("У пользователей API тайм-аут")[0].id == "api-timeout"
    assert "500" not in query_parts("500 сотрудников не могут войти")[1]
    assert query_parts("После обновления до 4.2.123 не скачивается отчёт")[0] == []
    assert search("Отчёт не скачивается, версия 4.2.123")[0].id == "report-download"
    assert search("пример " * 120 + "401")[0].id == "auth-v42-s32"
