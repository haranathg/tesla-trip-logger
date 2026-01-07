import os
import time
import sqlite3
import requests
from datetime import datetime
from flask import Flask, render_template_string, jsonify
from threading import Thread
import logging
import json

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

app = Flask(__name__)

# Configuration
TESLA_API_HOST = 'https://fleet-api.prd.na.vn.cloud.tesla.com'
TESLA_AUTH_HOST = 'https://auth.tesla.com'
ACCESS_TOKEN = os.environ.get('TESLA_ACCESS_TOKEN', '')
REFRESH_TOKEN = os.environ.get('TESLA_REFRESH_TOKEN', '')
CLIENT_ID = os.environ.get('TESLA_CLIENT_ID', '')
DB_PATH = '/data/trips.db'
TOKEN_FILE = '/data/tokens.json'

# Polling intervals (in seconds) - similar to TeslaLogger
POLL_DRIVING = 60          # Poll every 60s when driving
POLL_AWAKE = 120           # Poll every 2 min when awake but parked
POLL_ASLEEP = 900          # Poll every 15 min when asleep (just check state)
POLL_SLEEP_AFTER = 900     # Allow sleep after 15 min of inactivity

# State tracking
current_trip = None
last_odometer = None
current_access_token = ACCESS_TOKEN
last_driving_time = None   # Track when we last saw the car driving

def save_tokens(access_token, refresh_token):
    with open(TOKEN_FILE, 'w') as f:
        json.dump({'access_token': access_token, 'refresh_token': refresh_token}, f)

def load_tokens():
    global current_access_token, REFRESH_TOKEN
    try:
        if os.path.exists(TOKEN_FILE):
            with open(TOKEN_FILE, 'r') as f:
                tokens = json.load(f)
                current_access_token = tokens.get('access_token', ACCESS_TOKEN)
                REFRESH_TOKEN = tokens.get('refresh_token', REFRESH_TOKEN)
                logger.info("Loaded tokens from file")
    except Exception as e:
        logger.error(f"Error loading tokens: {e}")

def refresh_access_token():
    global current_access_token, REFRESH_TOKEN
    try:
        resp = requests.post(
            f'{TESLA_AUTH_HOST}/oauth2/v3/token',
            data={
                'grant_type': 'refresh_token',
                'client_id': CLIENT_ID,
                'refresh_token': REFRESH_TOKEN
            },
            timeout=30
        )
        if resp.status_code == 200:
            data = resp.json()
            current_access_token = data['access_token']
            REFRESH_TOKEN = data.get('refresh_token', REFRESH_TOKEN)
            save_tokens(current_access_token, REFRESH_TOKEN)
            logger.info("Successfully refreshed access token")
            return True
        else:
            logger.error(f"Token refresh failed: {resp.status_code} - {resp.text}")
            return False
    except Exception as e:
        logger.error(f"Token refresh error: {e}")
        return False

def init_db():
    conn = sqlite3.connect(DB_PATH)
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
            status TEXT DEFAULT 'in_progress'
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
    conn.close()
    logger.info("Database initialized")

def get_vehicle_state_only():
    """Check vehicle state without waking it up. Returns state string."""
    global current_access_token
    headers = {'Authorization': f'Bearer {current_access_token}'}

    try:
        resp = requests.get(f'{TESLA_API_HOST}/api/1/vehicles', headers=headers, timeout=30)

        if resp.status_code == 401:
            logger.info("Token expired, attempting refresh...")
            if refresh_access_token():
                headers = {'Authorization': f'Bearer {current_access_token}'}
                resp = requests.get(f'{TESLA_API_HOST}/api/1/vehicles', headers=headers, timeout=30)
            else:
                return None

        if resp.status_code != 200:
            logger.error(f"Failed to get vehicles: {resp.status_code} - {resp.text}")
            return None

        vehicles = resp.json().get('response', [])
        if not vehicles:
            logger.error("No vehicles found")
            return None

        vehicle = vehicles[0]
        return vehicle.get('state', 'unknown'), vehicle['id']

    except Exception as e:
        logger.error(f"Error checking vehicle state: {e}")
        return None, None

def get_vehicle_data(vehicle_id=None):
    """Get full vehicle data. Only call this when car is already online."""
    global current_access_token
    headers = {'Authorization': f'Bearer {current_access_token}'}

    try:
        # If no vehicle_id provided, get it first
        if not vehicle_id:
            resp = requests.get(f'{TESLA_API_HOST}/api/1/vehicles', headers=headers, timeout=30)
            if resp.status_code == 401:
                if refresh_access_token():
                    headers = {'Authorization': f'Bearer {current_access_token}'}
                    resp = requests.get(f'{TESLA_API_HOST}/api/1/vehicles', headers=headers, timeout=30)
                else:
                    return None
            if resp.status_code != 200:
                return None
            vehicles = resp.json().get('response', [])
            if not vehicles:
                return None
            vehicle = vehicles[0]
            vehicle_id = vehicle['id']
            if vehicle.get('state') != 'online':
                return {'state': vehicle.get('state'), 'online': False}

        resp = requests.get(
            f'{TESLA_API_HOST}/api/1/vehicles/{vehicle_id}/vehicle_data',
            headers=headers,
            params={'endpoints': 'location_data;drive_state;charge_state;vehicle_state'},
            timeout=30
        )

        if resp.status_code != 200:
            logger.error(f"Failed to get vehicle data: {resp.status_code} - {resp.text}")
            return None

        data = resp.json().get('response', {})
        data['online'] = True
        return data

    except Exception as e:
        logger.error(f"Error fetching vehicle data: {e}")
        return None

def reverse_geocode(lat, lng):
    try:
        time.sleep(1)
        resp = requests.get(
            f'https://nominatim.openstreetmap.org/reverse?lat={lat}&lon={lng}&format=json',
            headers={'User-Agent': 'TeslaTripLogger/1.0'},
            timeout=10
        )
        if resp.status_code == 200:
            data = resp.json()
            address = data.get('address', {})
            parts = []
            if address.get('house_number'):
                parts.append(address['house_number'])
            if address.get('road'):
                parts.append(address['road'])
            if address.get('city') or address.get('town') or address.get('village'):
                parts.append(address.get('city') or address.get('town') or address.get('village'))
            if address.get('state'):
                parts.append(address['state'])
            return ', '.join(parts) if parts else f'{lat:.4f}, {lng:.4f}'
    except Exception as e:
        logger.error(f"Geocoding error: {e}")
    return f'{lat:.4f}, {lng:.4f}'

def is_driving(vehicle_data):
    if not vehicle_data or not vehicle_data.get('online', False):
        return False
    drive_state = vehicle_data.get('drive_state', {})
    shift_state = drive_state.get('shift_state')
    speed = drive_state.get('speed') or 0
    return shift_state in ['D', 'R'] or speed > 0

def poll_vehicle():
    global current_trip, last_odometer, last_driving_time

    init_db()
    load_tokens()
    logger.info("Starting smart polling loop")
    logger.info(f"  Driving: {POLL_DRIVING}s, Awake: {POLL_AWAKE}s, Asleep: {POLL_ASLEEP}s")

    start_battery = None
    poll_interval = POLL_ASLEEP  # Start with slow polling

    while True:
        try:
            # First, just check the vehicle state (doesn't wake the car)
            state, vehicle_id = get_vehicle_state_only()

            if state is None:
                logger.warning("Could not get vehicle state")
                poll_interval = POLL_ASLEEP
                time.sleep(poll_interval)
                continue

            # If car is asleep and no active trip, let it sleep
            if state == 'asleep':
                if current_trip is None:
                    logger.info(f"Vehicle asleep, no active trip - sleeping for {POLL_ASLEEP}s")
                    poll_interval = POLL_ASLEEP
                    time.sleep(poll_interval)
                    continue
                else:
                    # We have an active trip but car went to sleep - unusual, end the trip
                    logger.warning("Vehicle asleep with active trip - ending trip")
                    conn = sqlite3.connect(DB_PATH)
                    c = conn.cursor()
                    c.execute('''
                        UPDATE trips SET end_time = ?, status = 'completed' WHERE id = ?
                    ''', (datetime.now().isoformat(), current_trip))
                    conn.commit()
                    conn.close()
                    current_trip = None
                    last_odometer = None
                    start_battery = None
                    poll_interval = POLL_ASLEEP
                    time.sleep(poll_interval)
                    continue

            # Car is online - get full data
            if state == 'online':
                vehicle_data = get_vehicle_data(vehicle_id)

                if vehicle_data and vehicle_data.get('online'):
                    drive_state = vehicle_data.get('drive_state', {})
                    charge_state = vehicle_data.get('charge_state', {})
                    vehicle_state = vehicle_data.get('vehicle_state', {})

                    lat = drive_state.get('latitude')
                    lng = drive_state.get('longitude')
                    odometer = vehicle_state.get('odometer')
                    battery = charge_state.get('battery_level')
                    battery_range = charge_state.get('battery_range')
                    charging_state = charge_state.get('charging_state')
                    driving = is_driving(vehicle_data)

                    # Update last driving time
                    if driving:
                        last_driving_time = datetime.now()

                    # Determine next poll interval based on state
                    if driving:
                        poll_interval = POLL_DRIVING
                        logger.info(f"Vehicle DRIVING - polling every {POLL_DRIVING}s")
                    elif current_trip is not None:
                        # Recently stopped, poll faster to catch trip end
                        poll_interval = POLL_DRIVING
                    elif charging_state == 'Charging':
                        poll_interval = POLL_AWAKE
                        logger.info(f"Vehicle charging - polling every {POLL_AWAKE}s")
                    elif last_driving_time and (datetime.now() - last_driving_time).total_seconds() < POLL_SLEEP_AFTER:
                        # Recently drove, stay active
                        poll_interval = POLL_AWAKE
                    else:
                        # Idle for a while, slow down polling to let car sleep
                        poll_interval = POLL_ASLEEP
                        logger.info(f"Vehicle idle - backing off to {POLL_ASLEEP}s to allow sleep")

                    # Log vehicle status
                    conn = sqlite3.connect(DB_PATH)
                    c = conn.cursor()
                    c.execute('''
                        INSERT INTO vehicle_status (timestamp, odometer, battery_level, battery_range, charging_state, state)
                        VALUES (?, ?, ?, ?, ?, ?)
                    ''', (datetime.now().isoformat(), odometer, battery, battery_range, charging_state,
                          'driving' if driving else ('charging' if charging_state == 'Charging' else 'parked')))
                    conn.commit()
                    conn.close()

                    if odometer:
                        logger.info(f"Vehicle: Driving={driving}, Battery={battery}%, Odometer={odometer:.1f}mi")

                    # Log location
                    if lat and lng:
                        conn = sqlite3.connect(DB_PATH)
                        c = conn.cursor()
                        c.execute('''
                            INSERT INTO locations (timestamp, lat, lng, odometer, battery_level, state)
                            VALUES (?, ?, ?, ?, ?, ?)
                        ''', (datetime.now().isoformat(), lat, lng, odometer, battery, 'driving' if driving else 'parked'))
                        conn.commit()
                        conn.close()

                    # Trip detection
                    if driving and current_trip is None:
                        # Wait for valid GPS coordinates if not available
                        start_lat, start_lng = lat, lng
                        if not start_lat or not start_lng:
                            # Try to get coordinates from a fresh API call
                            for retry in range(3):
                                time.sleep(2)
                                fresh_data = get_vehicle_data(vehicle_id)
                                if fresh_data and fresh_data.get('online'):
                                    fresh_drive = fresh_data.get('drive_state', {})
                                    start_lat = fresh_drive.get('latitude')
                                    start_lng = fresh_drive.get('longitude')
                                    if start_lat and start_lng:
                                        logger.info(f"Got GPS coordinates on retry {retry + 1}")
                                        break

                        address = reverse_geocode(start_lat, start_lng) if start_lat and start_lng else 'Unknown'
                        conn = sqlite3.connect(DB_PATH)
                        c = conn.cursor()
                        c.execute('''
                            INSERT INTO trips (start_time, start_lat, start_lng, start_address, start_odometer, start_battery, status)
                            VALUES (?, ?, ?, ?, ?, ?, 'in_progress')
                        ''', (datetime.now().isoformat(), start_lat, start_lng, address, odometer, battery))
                        current_trip = c.lastrowid
                        last_odometer = odometer
                        start_battery = battery
                        conn.commit()
                        conn.close()
                        logger.info(f"Trip {current_trip} started at {address}")

                    elif not driving and current_trip is not None:
                        # Wait for valid GPS coordinates if not available
                        end_lat, end_lng = lat, lng
                        if not end_lat or not end_lng:
                            # Try to get coordinates from a fresh API call
                            for retry in range(3):
                                time.sleep(2)
                                fresh_data = get_vehicle_data(vehicle_id)
                                if fresh_data and fresh_data.get('online'):
                                    fresh_drive = fresh_data.get('drive_state', {})
                                    end_lat = fresh_drive.get('latitude')
                                    end_lng = fresh_drive.get('longitude')
                                    if end_lat and end_lng:
                                        logger.info(f"Got GPS coordinates on retry {retry + 1}")
                                        break

                        address = reverse_geocode(end_lat, end_lng) if end_lat and end_lng else 'Unknown'
                        distance = (odometer - last_odometer) if odometer and last_odometer else 0

                        conn = sqlite3.connect(DB_PATH)
                        c = conn.cursor()
                        c.execute('SELECT start_time FROM trips WHERE id = ?', (current_trip,))
                        row = c.fetchone()
                        start_time = datetime.fromisoformat(row[0]) if row else datetime.now()
                        duration = (datetime.now() - start_time).total_seconds() / 60

                        c.execute('''
                            UPDATE trips
                            SET end_time = ?, end_lat = ?, end_lng = ?, end_address = ?,
                                distance_miles = ?, duration_minutes = ?, end_odometer = ?, end_battery = ?, status = 'completed'
                            WHERE id = ?
                        ''', (datetime.now().isoformat(), end_lat, end_lng, address, distance, duration, odometer, battery, current_trip))
                        conn.commit()
                        conn.close()
                        logger.info(f"Trip {current_trip} ended: {distance:.1f}mi, {duration:.0f}min, Battery: {start_battery}%>{battery}%")
                        current_trip = None
                        last_odometer = None
                        start_battery = None
            else:
                # Unknown state
                logger.info(f"Vehicle state: {state}")
                poll_interval = POLL_ASLEEP

        except Exception as e:
            logger.error(f"Poll error: {e}")
            poll_interval = POLL_ASLEEP

        time.sleep(poll_interval)

# Web Dashboard
DASHBOARD_HTML = '''
<!DOCTYPE html>
<html>
<head>
    <title>Tesla Trip Logger</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="refresh" content="60">
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #1a1a2e; color: #eee; padding: 20px; }
        h1 { color: #e94560; margin-bottom: 10px; }
        h2 { color: #e94560; margin: 30px 0 15px 0; font-size: 1.3em; }
        .stats { display: flex; gap: 15px; margin-bottom: 20px; flex-wrap: wrap; }
        .stat-card { background: #16213e; padding: 15px 20px; border-radius: 10px; min-width: 130px; }
        .stat-value { font-size: 1.8em; color: #e94560; }
        .stat-label { color: #888; font-size: 0.85em; }
        .status-bar { display: flex; gap: 15px; align-items: center; flex-wrap: wrap; background: #16213e; padding: 15px 20px; border-radius: 10px; margin-bottom: 20px; }
        .status-bar .stat { }
        .status-bar .label { color: #888; font-size: 0.75em; }
        .status-bar .value { font-size: 1.2em; color: #fff; }
        .status-bar .value.highlight { color: #e94560; }
        .status-bar .refresh-btn { margin-left: auto; }
        .status-bar .divider { width: 1px; height: 30px; background: #333; }
        table { width: 100%; border-collapse: collapse; background: #16213e; border-radius: 10px; overflow: hidden; }
        th, td { padding: 12px 15px; text-align: left; border-bottom: 1px solid #1a1a2e; }
        th { background: #0f3460; color: #e94560; }
        tr:hover { background: #1a1a40; }
        .status-completed { color: #4ecca3; }
        .status-in_progress { color: #ffc107; }
        .refresh-btn { background: #e94560; color: white; border: none; padding: 8px 16px; border-radius: 5px; cursor: pointer; font-size: 0.85em; }
        .refresh-btn:hover { background: #ff6b6b; }
        .address { max-width: 200px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .updated { color: #888; font-size: 0.8em; margin-bottom: 15px; }
        .battery { color: #4ecca3; }
        .battery-used { color: #ffc107; font-size: 0.85em; }
    </style>
</head>
<body>
    <h1>Tesla Trip Logger</h1>
    <p class="updated">Last updated: {{ now }} (auto-refreshes every 60s)</p>

    <div class="status-bar">
        {% if vehicle %}
        <div class="stat">
            <div class="label">Odometer</div>
            <div class="value">{{ "%.1f"|format(vehicle.odometer or 0) }} mi</div>
        </div>
        <div class="stat">
            <div class="label">Battery</div>
            <div class="value battery">{{ vehicle.battery_level or 0 }}%</div>
        </div>
        <div class="stat">
            <div class="label">Range</div>
            <div class="value">{{ "%.0f"|format(vehicle.battery_range or 0) }} mi</div>
        </div>
        <div class="stat">
            <div class="label">State</div>
            <div class="value">{{ vehicle.state or 'Unknown' }}</div>
        </div>
        <div class="divider"></div>
        {% endif %}
        <div class="stat">
            <div class="label">Total Trips</div>
            <div class="value highlight">{{ total_trips }}</div>
        </div>
        <div class="stat">
            <div class="label">Total Hours</div>
            <div class="value highlight">{{ "%.1f"|format(total_hours) }}</div>
        </div>
        <button class="refresh-btn" onclick="location.reload()">Refresh</button>
    </div>

    <h2>Recent Trips</h2>
    <table>
        <thead>
            <tr>
                <th>Date</th>
                <th>From</th>
                <th>To</th>
                <th>Distance</th>
                <th>Duration</th>
                <th>Battery</th>
                <th>Odometer</th>
            </tr>
        </thead>
        <tbody>
            {% for trip in trips %}
            <tr>
                <td>{{ trip.date }}</td>
                <td class="address" title="{{ trip.start_address }}">{{ trip.start_address }}</td>
                <td class="address" title="{{ trip.end_address }}">{{ trip.end_address or "-" }}</td>
                <td>{{ "%.1f"|format(trip.distance or 0) }} mi</td>
                <td>{{ "%.0f"|format(trip.duration or 0) }} min</td>
                <td>
                    <span class="battery">{{ trip.start_battery or "?" }}% to {{ trip.end_battery or "?" }}%</span>
                    {% if trip.start_battery and trip.end_battery %}
                    <br><span class="battery-used">(-{{ trip.start_battery - trip.end_battery }}%)</span>
                    {% endif %}
                </td>
                <td>{{ "%.0f"|format(trip.end_odometer or 0) }} mi</td>
            </tr>
            {% endfor %}
            {% if not trips %}
            <tr>
                <td colspan="7" style="text-align: center; color: #888;">No trips recorded yet. Take a drive!</td>
            </tr>
            {% endif %}
        </tbody>
    </table>
</body>
</html>
'''

@app.route('/')
def dashboard():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    # Get trips
    c.execute('SELECT * FROM trips ORDER BY start_time DESC LIMIT 100')
    rows = c.fetchall()

    trips = []
    for row in rows:
        trips.append({
            'date': row['start_time'][:16].replace('T', ' ') if row['start_time'] else '',
            'start_address': row['start_address'] or 'Unknown',
            'end_address': row['end_address'],
            'distance': row['distance_miles'] or 0,
            'duration': row['duration_minutes'] or 0,
            'start_battery': row['start_battery'],
            'end_battery': row['end_battery'],
            'end_odometer': row['end_odometer'],
            'status': row['status']
        })

    # Get stats
    c.execute('SELECT COUNT(*) as cnt, SUM(distance_miles) as miles, SUM(duration_minutes) as mins FROM trips WHERE status = "completed"')
    stats = c.fetchone()

    # Get latest vehicle status
    c.execute('SELECT * FROM vehicle_status ORDER BY timestamp DESC LIMIT 1')
    vehicle = c.fetchone()

    conn.close()

    return render_template_string(
        DASHBOARD_HTML,
        trips=trips,
        total_trips=stats['cnt'] or 0,
        total_miles=stats['miles'] or 0,
        total_hours=(stats['mins'] or 0) / 60,
        vehicle=dict(vehicle) if vehicle else None,
        now=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    )

@app.route('/api/trips')
def api_trips():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute('SELECT * FROM trips ORDER BY start_time DESC LIMIT 100')
    trips = [dict(row) for row in c.fetchall()]
    conn.close()
    return jsonify(trips)

@app.route('/api/status')
def api_status():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute('SELECT * FROM vehicle_status ORDER BY timestamp DESC LIMIT 1')
    vehicle = c.fetchone()
    conn.close()
    return jsonify(dict(vehicle) if vehicle else {})

if __name__ == '__main__':
    poll_thread = Thread(target=poll_vehicle, daemon=True)
    poll_thread.start()
    app.run(host='0.0.0.0', port=5000)
