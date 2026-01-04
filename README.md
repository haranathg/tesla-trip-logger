# Tesla Trip Logger

A simple Tesla trip logging application that tracks your drives, including start/end locations, distance, duration, odometer readings, and battery levels.

## Features

- **Trip Logging**: Automatically detects and logs trips with start/end locations, times, distances
- **Smart Polling**: Checks vehicle state without waking it; only fetches full data when car is already online
- **Odometer & Battery Tracking**: Records odometer and battery level at trip start/end
- **Web Dashboard**: Simple web interface to view trip history
- **SQLite Storage**: Lightweight database, no external dependencies
- **Docker Ready**: Easy deployment with Docker Compose

## Polling Intervals

The app uses smart polling to minimize battery drain:

- **Driving**: Poll every 60 seconds
- **Awake (parked)**: Poll every 2 minutes
- **Asleep**: Check state every 15 minutes (doesn't wake the car)

## Setup

### 1. Get Tesla API Credentials

You need a Tesla Developer account and OAuth tokens:

1. Create an app at [developer.tesla.com](https://developer.tesla.com)
2. Generate access and refresh tokens using the OAuth flow

### 2. Configure Environment

Create a `.env` file with your credentials:

```bash
TESLA_ACCESS_TOKEN=your_access_token
TESLA_REFRESH_TOKEN=your_refresh_token
TESLA_CLIENT_ID=your_client_id
```

### 3. Run with Docker

```bash
docker compose up -d
```

The web dashboard will be available at `http://localhost:5050`

## Migration from TeslaLogger

If you have historical data from TeslaLogger, use the migration script:

```bash
python migrate_teslalogger.py /path/to/backup.sql /data/trips.db
```

## API Endpoints

- `GET /` - Web dashboard with trip history
- `GET /api/trips` - JSON list of all trips
- `GET /api/status` - Current vehicle status

## License

MIT
