# Tesla Trip Logger - Development Notes

## Synology NAS Deployment

### SSH Access
```bash
ssh haranath@192.168.1.74
```

### File Locations on Synology
- App directory: `/volume1/docker/tesla-trip-logger/`
- Data directory: `/volume1/docker/tesla-trip-logger/data/`
- Database: `/volume1/docker/tesla-trip-logger/data/trips.db`

### Deploying Changes (Preferred Method)
1. Push changes to GitHub from local machine
2. SSH into Synology and pull + rebuild:
```bash
ssh haranath@192.168.1.74
cd /volume1/docker/tesla-trip-logger
git pull
sudo docker compose down && sudo docker compose up -d --build
```

### Manual File Copy (Fallback)
If git isn't working, SCP doesn't work (subsystem request fails), use cat pipe instead:
```bash
cat /Users/haranath/genai/tesla-trip-logger/app.py | ssh haranath@192.168.1.74 "cat > /volume1/docker/tesla-trip-logger/app.py"
```

### Viewing Logs
```bash
sudo docker compose logs -f
```

## Local Development

### Running Locally
```bash
cd /Users/haranath/genai/tesla-trip-logger
python app.py
```

### Environment Variables Required
- `TESLA_ACCESS_TOKEN`
- `TESLA_REFRESH_TOKEN`
- `TESLA_CLIENT_ID`

## Git Repository
- Remote: `github.com:haranathg/tesla-trip-logger.git`
- Synology has git configured - use `git pull` to update
