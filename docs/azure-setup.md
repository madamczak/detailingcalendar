# Azure setup (Azure CLI, PowerShell 5.1)

Creates: resource group, storage account with the Table Storage tables, and an Azure Static Web App (Free plan) that hosts the frontend and the managed Python API.

Prerequisites: Azure CLI (`az --version`), Azure Functions Core Tools, Azurite,
the SWA CLI, Node.js/npm, an Azure subscription, and permission to create resources.

## 1. Sign in and choose subscription

```powershell
az login
az account list --output table
az account set --subscription "<subscription-id-or-name>"
```

## 2. Variables

Storage account names must be globally unique, 3-24 characters, lowercase letters and digits only.

```powershell
$RG = "rg-detailingcalendar"
$LOCATION = "westeurope"
$STORAGE = "stdetailingcal$(Get-Random -Maximum 99999)"
$SWA = "swa-detailingcalendar"
$REPO = "https://github.com/madamczak/detailingcalendar"
$STORAGE
```

Write down the storage account name that was printed.

## 3. Resource group

```powershell
az group create --name $RG --location $LOCATION
```

## 4. Storage account (Table Storage)

```powershell
az storage account create `
  --name $STORAGE `
  --resource-group $RG `
  --location $LOCATION `
  --sku Standard_LRS `
  --kind StorageV2 `
  --min-tls-version TLS1_2 `
  --allow-blob-public-access false
```

Create the tables from `DESIGN.md` section 4:

```powershell
$CONN = az storage account show-connection-string --name $STORAGE --resource-group $RG --query connectionString --output tsv
$tables = "Users","Vehicles","Facilities","Bays","FacilityMembers","Services","Exceptions","Slots","Appointments","ClientAppointments","Notes"
foreach ($t in $tables) { az storage table create --name $t --connection-string $CONN }
```

Verify:

```powershell
az storage table list --connection-string $CONN --output table
```

## 5. Static Web App (Free plan)

Run this after `frontend/` and `backend/` exist in the repo, because the command creates a GitHub Actions workflow that builds them.

```powershell
az staticwebapp create `
  --name $SWA `
  --resource-group $RG `
  --location $LOCATION `
  --sku Free `
  --source $REPO `
  --branch main `
  --app-location "frontend" `
  --api-location "backend" `
  --output-location "dist" `
  --login-with-github
```

This opens a GitHub device-login flow and commits a workflow file to `.github/workflows/` in the repo. Run `git pull` afterwards. Static Web Apps are available in a limited set of regions (e.g. `westeurope`, `westus2`, `centralus`, `eastus2`, `eastasia`).

## 6. App settings for the API

Managed Functions in Static Web Apps cannot use a managed identity, so the API gets the storage connection string as an app setting (never commit it):

```powershell
az staticwebapp appsettings set `
  --name $SWA `
  --resource-group $RG `
  --setting-names "STORAGE_CONNECTION_STRING=$CONN"
```

Verify the names (values are hidden):

```powershell
az staticwebapp appsettings list --name $SWA --resource-group $RG --query "properties" 
```

For local development use Azurite (`UseDevelopmentStorage=true`) in `backend/local.settings.json` (git-ignored).

## 7. Useful commands

```powershell
az staticwebapp show --name $SWA --resource-group $RG --query defaultHostname --output tsv
az staticwebapp users list --name $SWA --resource-group $RG --output table
```

For local development, create the Python environment and run the existing tests:

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r backend\requirements.txt
Copy-Item backend\local.settings.json.example backend\local.settings.json
.\.venv\Scripts\python -m pytest backend\tests
```

Start Azurite, then run the Functions host from the repository root:

```powershell
func start --script-root backend
```

In another terminal, install the frontend dependencies and start Vite:

```powershell
cd frontend
npm install
npm run dev
```

For SWA authentication emulation, run the SWA CLI against Vite and the local
Functions host (the app is served at `http://localhost:4280`):

```powershell
swa start http://localhost:5173 --api-location http://localhost:7071
```

The deployment workflow in `.github/workflows/deploy.yml` requires the repository
secret `AZURE_STATIC_WEB_APPS_API_TOKEN`, created with the Static Web App. The
backend requires `STORAGE_CONNECTION_STRING` when running in Azure Functions.
Unit tests use an in-memory repository when no Functions host is active; configure
Azurite locally and the storage connection string in Azure for persistent data.

## 8. Clean up (deletes everything)

```powershell
az group delete --name $RG --yes --no-wait
```

## Notes

- Nightly backups are handled separately (see `DESIGN.md` section 2).
- Free plan authentication: only the pre-configured providers (GitHub and Microsoft Entra ID). Custom providers such as Google need the Standard plan. See `DESIGN.md` section 10.
- Verify current Free-plan limits and supported Python versions for managed Functions in the Azure docs before deploying.
