#!/usr/bin/env python3
"""
Migration script to import TeslaLogger data into the new Tesla Trip Logger SQLite database.
Parses the MySQL backup SQL file and extracts trips with associated position data.
"""

import re
import sqlite3
from datetime import datetime
from collections import defaultdict

# Configuration
SQL_BACKUP_PATH = '/volume1/docker/TeslaLogger/backup_before_update_20251216.sql'
SQLITE_DB_PATH = '/data/trips.db'

# Conversion factor
KM_TO_MILES = 0.621371

def parse_insert_values(sql_line):
    """Parse INSERT INTO ... VALUES (...),(...) SQL statements."""
    # Find the VALUES part
    values_match = re.search(r'VALUES\s*(.+)$', sql_line, re.IGNORECASE)
    if not values_match:
        return []

    values_str = values_match.group(1)
    rows = []
    current_row = []
    current_value = ''
    in_quotes = False
    paren_depth = 0

    i = 0
    while i < len(values_str):
        char = values_str[i]

        if char == "'" and (i == 0 or values_str[i-1] != '\\'):
            in_quotes = not in_quotes
            current_value += char
        elif char == '(' and not in_quotes:
            paren_depth += 1
            if paren_depth == 1:
                current_value = ''
            else:
                current_value += char
        elif char == ')' and not in_quotes:
            paren_depth -= 1
            if paren_depth == 0:
                if current_value:
                    current_row.append(parse_value(current_value))
                rows.append(current_row)
                current_row = []
                current_value = ''
            else:
                current_value += char
        elif char == ',' and not in_quotes and paren_depth == 1:
            current_row.append(parse_value(current_value))
            current_value = ''
        else:
            current_value += char

        i += 1

    return rows

def parse_value(value_str):
    """Parse a single SQL value."""
    value_str = value_str.strip()
    if value_str.upper() == 'NULL':
        return None
    if value_str.startswith("'") and value_str.endswith("'"):
        return value_str[1:-1].replace("\\'", "'").replace("\\\\", "\\")
    try:
        if '.' in value_str:
            return float(value_str)
        return int(value_str)
    except ValueError:
        return value_str

def read_sql_backup(backup_path):
    """Read and parse the SQL backup file."""
    print(f"Reading backup file: {backup_path}")

    pos_data = {}  # id -> {lat, lng, odometer, battery_level, address, datum}
    drivestate_data = []  # List of drive records

    current_table = None
    buffer = ''
    in_values = False

    with open(backup_path, 'r', encoding='utf-8', errors='replace') as f:
        for line_num, line in enumerate(f, 1):
            if line_num % 100000 == 0:
                print(f"  Processing line {line_num}...")

            line_stripped = line.strip()

            # Detect which table we're inserting into
            if 'INSERT INTO `pos`' in line:
                current_table = 'pos'
                in_values = False
                buffer = ''
            elif 'INSERT INTO `drivestate`' in line:
                current_table = 'drivestate'
                in_values = False
                buffer = ''
            elif line.startswith('INSERT INTO') or line.startswith('CREATE TABLE') or line.startswith('LOCK TABLES') or line.startswith('UNLOCK TABLES'):
                # End current table processing
                if current_table and buffer:
                    rows = parse_insert_values('VALUES ' + buffer)
                    process_rows(current_table, rows, pos_data, drivestate_data)
                current_table = None
                in_values = False
                buffer = ''
                continue

            if current_table:
                # Check if this line starts with VALUES
                if 'VALUES' in line_stripped and not in_values:
                    in_values = True
                    # Get everything after VALUES
                    idx = line_stripped.find('VALUES')
                    buffer = line_stripped[idx + 6:].strip()
                elif in_values:
                    # Continue accumulating data lines
                    buffer += line_stripped

                # Check if this insert statement is complete
                if in_values and buffer.rstrip().endswith(';'):
                    rows = parse_insert_values('VALUES ' + buffer)
                    process_rows(current_table, rows, pos_data, drivestate_data)
                    buffer = ''
                    in_values = False

    # Process any remaining buffer
    if current_table and buffer:
        rows = parse_insert_values('VALUES ' + buffer)
        process_rows(current_table, rows, pos_data, drivestate_data)

    print(f"  Found {len(pos_data)} position records")
    print(f"  Found {len(drivestate_data)} drive records")

    return pos_data, drivestate_data

def process_rows(table_name, rows, pos_data, drivestate_data):
    """Process parsed rows and add to appropriate data structure."""
    if table_name == 'pos':
        for row in rows:
            if len(row) >= 12:
                # pos columns: id, Datum, lat, lng, speed, power, odometer,
                # ideal_battery_range_km, address, outside_temp, altitude, battery_level, ...
                pos_id = row[0]
                pos_data[pos_id] = {
                    'datum': row[1],
                    'lat': row[2],
                    'lng': row[3],
                    'odometer': row[6],  # in miles (TeslaLogger stores in miles)
                    'battery_level': row[11],
                    'address': row[8] if len(row) > 8 else None
                }

    elif table_name == 'drivestate':
        for row in rows:
            if len(row) >= 18:
                # drivestate columns: id, StartDate, StartPos, EndDate, EndPos,
                # outside_temp_avg, speed_max, power_max, power_min, power_avg,
                # meters_up, meters_down, distance_up_km, distance_down_km,
                # distance_flat_km, height_max, height_min, CarID, ...
                drivestate_data.append({
                    'id': row[0],
                    'start_date': row[1],
                    'start_pos': row[2],
                    'end_date': row[3],
                    'end_pos': row[4],
                    'distance_up_km': row[12] if row[12] else 0,
                    'distance_down_km': row[13] if row[13] else 0,
                    'distance_flat_km': row[14] if row[14] else 0,
                })

def init_sqlite_db(db_path):
    """Initialize SQLite database with the same schema as the trip logger."""
    conn = sqlite3.connect(db_path)
    c = conn.cursor()

    c.execute('''
        CREATE TABLE IF NOT EXISTS trips (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            start_time TEXT NOT NULL,
            end_time TEXT,
            start_lat REAL,
            start_lng REAL,
            start_address TEXT,
            end_lat REAL,
            end_lng REAL,
            end_address TEXT,
            distance_miles REAL,
            duration_minutes REAL,
            start_odometer REAL,
            end_odometer REAL,
            start_battery INTEGER,
            end_battery INTEGER,
            status TEXT DEFAULT 'completed'
        )
    ''')

    c.execute('''
        CREATE TABLE IF NOT EXISTS locations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            lat REAL,
            lng REAL,
            odometer REAL,
            battery_level INTEGER,
            state TEXT
        )
    ''')

    c.execute('''
        CREATE TABLE IF NOT EXISTS vehicle_status (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            odometer REAL,
            battery_level INTEGER,
            battery_range REAL,
            charging_state TEXT,
            state TEXT
        )
    ''')

    conn.commit()
    return conn

def migrate_trips(pos_data, drivestate_data, conn):
    """Migrate trips from TeslaLogger to the new SQLite database."""
    c = conn.cursor()

    # Check existing trips to avoid duplicates
    c.execute('SELECT start_time FROM trips')
    existing_starts = set(row[0] for row in c.fetchall())

    imported = 0
    skipped = 0

    for drive in drivestate_data:
        start_date = drive['start_date']
        end_date = drive['end_date']

        # Skip if already imported
        if start_date in existing_starts:
            skipped += 1
            continue

        # Get position data
        start_pos = pos_data.get(drive['start_pos'], {})
        end_pos = pos_data.get(drive['end_pos'], {})

        # Calculate total distance in miles
        total_km = (drive['distance_up_km'] or 0) + (drive['distance_down_km'] or 0) + (drive['distance_flat_km'] or 0)
        distance_miles = total_km * KM_TO_MILES

        # Calculate duration in minutes
        try:
            start_dt = datetime.strptime(start_date, '%Y-%m-%d %H:%M:%S')
            end_dt = datetime.strptime(end_date, '%Y-%m-%d %H:%M:%S') if end_date else start_dt
            duration_minutes = (end_dt - start_dt).total_seconds() / 60
        except (ValueError, TypeError):
            duration_minutes = 0

        # Skip very short trips (likely GPS noise)
        if distance_miles < 0.1 and duration_minutes < 2:
            skipped += 1
            continue

        c.execute('''
            INSERT INTO trips (
                start_time, end_time, start_lat, start_lng, start_address,
                end_lat, end_lng, end_address, distance_miles, duration_minutes,
                start_odometer, end_odometer, start_battery, end_battery, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'completed')
        ''', (
            start_date,
            end_date,
            start_pos.get('lat'),
            start_pos.get('lng'),
            start_pos.get('address'),
            end_pos.get('lat'),
            end_pos.get('lng'),
            end_pos.get('address'),
            round(distance_miles, 2),
            round(duration_minutes, 1),
            start_pos.get('odometer'),
            end_pos.get('odometer'),
            int(start_pos.get('battery_level')) if start_pos.get('battery_level') else None,
            int(end_pos.get('battery_level')) if end_pos.get('battery_level') else None
        ))

        imported += 1

        if imported % 500 == 0:
            print(f"  Imported {imported} trips...")
            conn.commit()

    conn.commit()
    print(f"\nMigration complete!")
    print(f"  Imported: {imported} trips")
    print(f"  Skipped: {skipped} (duplicates or short trips)")

def main():
    import sys

    # Allow overriding paths via command line
    sql_path = sys.argv[1] if len(sys.argv) > 1 else SQL_BACKUP_PATH
    db_path = sys.argv[2] if len(sys.argv) > 2 else SQLITE_DB_PATH

    print("=" * 60)
    print("TeslaLogger to Tesla Trip Logger Migration")
    print("=" * 60)
    print(f"\nSource: {sql_path}")
    print(f"Target: {db_path}")
    print()

    # Read SQL backup
    pos_data, drivestate_data = read_sql_backup(sql_path)

    # Initialize SQLite DB
    print(f"\nInitializing SQLite database: {db_path}")
    conn = init_sqlite_db(db_path)

    # Migrate data
    print("\nMigrating trips...")
    migrate_trips(pos_data, drivestate_data, conn)

    # Show summary
    c = conn.cursor()
    c.execute('SELECT COUNT(*), SUM(distance_miles), MIN(start_time), MAX(start_time) FROM trips')
    row = c.fetchone()
    print(f"\nDatabase Summary:")
    print(f"  Total trips: {row[0]}")
    print(f"  Total miles: {row[1]:.1f}" if row[1] else "  Total miles: 0")
    print(f"  Date range: {row[2]} to {row[3]}")

    conn.close()
    print("\nDone!")

if __name__ == '__main__':
    main()
