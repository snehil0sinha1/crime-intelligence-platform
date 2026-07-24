# -----------------------------
# CHANGE THESE TWO VALUES ONLY
# -----------------------------
TABLE_NAME = "CaseMaster"
KEY_COLUMN = "CaseMasterID"
# -----------------------------


def cleanup_duplicates(app, payload):
    zcql = app.zcql()

    total_deleted = 0
    iteration = 1

    while True:

        query = f"""
        DELETE FROM {TABLE_NAME}
        WHERE MODIFIEDTIME <> (
            SELECT MAX(MODIFIEDTIME)
            FROM {TABLE_NAME}
            WHERE {KEY_COLUMN} = {TABLE_NAME}.{KEY_COLUMN}
        )
        """

        result = zcql.execute_query(query)

        deleted = int(result[0][TABLE_NAME]["DELETED_ROWS_COUNT"])

        print(f"Run {iteration}: Deleted {deleted} rows")

        total_deleted += deleted

        if deleted == 0:
            break

        iteration += 1

    return {
        "success": True,
        "table": TABLE_NAME,
        "total_deleted": total_deleted,
        "iterations": iteration,
    }