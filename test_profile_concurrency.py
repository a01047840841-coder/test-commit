"""Exercise the unique-conflict branch that PostgreSQL first writes can reach."""
from sqlalchemy import event


def test_first_profile_save_recovers_when_another_write_wins_insert(client, auth_headers):
    from api import auth

    user_id = client.get("/me", headers=auth_headers).json()["id"]
    injected = False

    def insert_competing_profile(connection, cursor, statement, parameters, context, executemany):
        nonlocal injected
        if not injected and statement.startswith("UPDATE profiles "):
            injected = True
            # SQLite serializes actual writers; insert between UPDATE and INSERT
            # to recreate the database state a concurrent PostgreSQL commit creates.
            connection.exec_driver_sql(
                "INSERT INTO profiles(user_id,data,updated_at) VALUES (?,?,?)",
                (user_id, '{"schema_version":2,"income_bracket":1}', "2026-10-29 00:00:00"),
            )

    event.listen(auth.engine, "after_cursor_execute", insert_competing_profile)
    try:
        response = client.put("/me/profile", headers=auth_headers,
                              json={"income_bracket": 4, "semester": "대학4학기"})
        assert response.status_code == 200
        stored = client.get("/me/profile", headers=auth_headers).json()
        assert stored["income_bracket"] == 4
        assert stored["semester"] == "대학4학기"
    finally:
        event.remove(auth.engine, "after_cursor_execute", insert_competing_profile)
