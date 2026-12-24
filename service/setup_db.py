"""Create tables and the restricted application user. Run once per release, as the database owner.

The application user can add audit entries but has no right to change or delete them,
so a compromised API or worker cannot rewrite history.
"""

from psycopg import sql
from sqlalchemy import text

import service.jobs  # noqa: F401  (registers the job tables)
from governance import create_schema, make_engine
from service.settings import database_url, required

GRANTS = """
GRANT USAGE ON SCHEMA public TO {user};
GRANT SELECT, INSERT ON audit, versions TO {user};
GRANT SELECT, INSERT, DELETE, UPDATE (decided_seq) ON queue TO {user};
GRANT SELECT, INSERT, UPDATE ON jobs, tasks TO {user};
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {user};
"""


def setup(engine, user: str, password: str):
    create_schema(engine)
    name = sql.Identifier(user)
    with engine.begin() as conn:
        cursor = conn.connection.driver_connection.cursor()
        exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :u"), {"u": user}).first()
        cursor.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}" if exists else "CREATE ROLE {} LOGIN PASSWORD {}")
                       .format(name, sql.Literal(password)))
        for statement in filter(str.strip, GRANTS.split(";")):
            cursor.execute(sql.SQL(statement).format(user=name))


if __name__ == "__main__":
    setup(make_engine(database_url()), required("APP_DB_USER"), required("APP_DB_PASSWORD"))
    print("Database is ready")
