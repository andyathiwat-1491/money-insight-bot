"""Print the approved local Production CA path for the receipt launcher."""

from scripts.test_supabase_production_connection import find_ca


if __name__ == "__main__":
    print(find_ca().resolve())
