"""
Clear stored articles. Your topics, sources, and settings are never touched.

Usage (run from the backend folder):
    python clear_articles.py --older-than 30            # articles published over 30 days ago
    python clear_articles.py --all                      # every article
    python clear_articles.py --all --keep-saved         # ...except stories you saved
    python clear_articles.py --all --keep-rated         # ...except ones you gave thumbs up/down
    python clear_articles.py --all --dry-run            # just show how many would be deleted

Deleting an article also deletes its topic matches, its saved flag, and its feedback. That
happens automatically (ON DELETE CASCADE in the schema), so --keep-rated matters if you want
to hold on to your 👍/👎 labels for evaluating the AI later.
"""
import argparse
from datetime import datetime, timedelta, timezone

import db


def main() -> None:
    parser = argparse.ArgumentParser(description="Clear stored articles.")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--all", action="store_true", help="delete every article")
    which.add_argument("--older-than", type=int, metavar="DAYS",
                       help="delete articles published more than DAYS days ago")
    parser.add_argument("--keep-saved", action="store_true", help="keep saved stories")
    parser.add_argument("--keep-rated", action="store_true",
                        help="keep stories you gave feedback on")
    parser.add_argument("--dry-run", action="store_true", help="show the count and stop")
    args = parser.parse_args()

    # connect() would quietly create a brand-new empty database, so check first.
    if not db.DB_PATH.exists():
        print(f"No database found at {db.DB_PATH.resolve()}")
        print("Run this from the backend folder, where the data folder lives.")
        return

    # Build the WHERE clause from fixed text; the values go in as parameters.
    conditions: list[str] = []
    params: list = []
    if args.older_than is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=args.older_than)
        conditions.append("published < ?")
        params.append(db.to_iso(cutoff))
    if args.keep_saved:
        conditions.append("id NOT IN (SELECT article_id FROM saved)")
    if args.keep_rated:
        conditions.append("id NOT IN (SELECT article_id FROM feedback)")
    where = (" WHERE " + " AND ".join(conditions)) if conditions else ""

    # db.get_conn() switches foreign keys on, which is what makes the cascade work.
    with db.get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
        doomed = conn.execute(f"SELECT COUNT(*) FROM articles{where}", params).fetchone()[0]
        print(f"Database: {db.DB_PATH.resolve()}")
        print(f"{doomed} of {total} articles would be deleted.")

        if args.dry_run or doomed == 0:
            return
        if input("Type 'yes' to delete them: ").strip().lower() != "yes":
            print("Cancelled. Nothing was deleted.")
            return

        conn.execute(f"DELETE FROM articles{where}", params)
        remaining = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
        print(f"Deleted {doomed}. {remaining} articles remain.")


if __name__ == "__main__":
    main()
