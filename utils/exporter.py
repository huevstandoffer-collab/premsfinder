"""CSV-экспорт результатов."""
import csv
import io

from database.models import nft_label, premium_label

HEADER = ["telegram_id", "username", "premium", "nft", "gifts_count", "status"]

EXPORT_KINDS = {
    "all": "Все проверенные",
    "premium": "Только Premium",
    "nft": "Только с NFT",
    "both": "Premium + NFT",
}


def build_csv(rows: list[dict], nft_column: str = "has_nft") -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(HEADER)
    for row in rows:
        count = row["gifts_count"]
        writer.writerow([
            row["telegram_id"],
            row["username"] or "",
            premium_label(row["is_premium"]),
            nft_label(row[nft_column]),
            "UNKNOWN" if count is None else count,
            row["scan_status"],
        ])
    return buffer.getvalue().encode("utf-8")
