# aruba-client

Python client for the [Aruba Central](https://developer.arubanetworks.com/aruba-central) network monitoring API and the [HPE Aruba UXI](https://developer.arubanetworks.com/uxi) sensor API.

Uses **MSP token exchange** (RFC 8693) so a single set of MSP credentials can access all tenant workspaces; no per-tenant API keys needed. Returns typed pydantic models with a `CentralResponse` wrapper that keeps both the raw payload and a lazily-parsed model.

[![Tests](https://github.com/workfloworchestrator/aruba-client/actions/workflows/tests.yml/badge.svg)](https://github.com/workfloworchestrator/aruba-client/actions/workflows/tests.yml)
[![Docs](https://readthedocs.org/projects/aruba-client/badge/?version=latest)](https://aruba-client.readthedocs.io/en/latest/)

## Installation

```bash
pip install aruba-client
```

## Quick start

```bash
export ARUBA_MSP_CLIENT_ID=...
export ARUBA_MSP_CLIENT_SECRET=...
export ARUBA_MSP_WORKSPACE_ID=...
export ARUBA_GREENLAKE_OAUTH_URL=https://global.api.greenlake.hpe.com/authorization/v2/oauth2
```

```python
from aruba_client import get_central_client, get_new_central_sites, get_new_central_aps

conn = get_central_client("My Tenant")
registry = get_new_central_sites(conn).parsed()
site = registry.find_by_name("My Site")
aps = get_new_central_aps(conn, site=site.id).parsed()
```

### UXI sensors

UXI has its own GreenLake API client, one per UXI dashboard (the MSP credentials are not accepted by
the UXI API and the MSP token exchange does not reach a tenant's dashboard):

```bash
export ARUBA_UXI_CLIENT_ID=...
export ARUBA_UXI_CLIENT_SECRET=...
export ARUBA_UXI_REGION=us-production   # the region the dashboard is provisioned in
```

```python
from aruba_client import get_uxi_client, uxi

client = get_uxi_client()
registry = uxi.get_groups(client).parsed()
group = uxi.find_group(registry, site.name)          # UXI groups are named after Central sites
sensors = uxi.get_group_sensors(client, registry.subtree_ids(group)).parsed()
online = sum(uxi.get_sensor_status(client, s.id).parsed().is_online is True for s in sensors)
```

### License expiry

Subscriptions (licenses) are read from the HPE GreenLake MSP workspace with the same MSP
credentials; the MSP API client needs `ccs.subscription-management.subscription.read`:

```python
from aruba_client import get_expiring_subscriptions

for sub in get_expiring_subscriptions("My Tenant", within_days=90):
    print(sub.key, sub.tier, sub.end_time, sub.device_count)
```

Per device (serial) instead of per subscription, e.g. to store the license end on each AP:

```python
from aruba_client import get_device_subscriptions, get_msp_subscriptions

pool = get_msp_subscriptions().raw  # fetch the pool once when walking all tenants
for device in get_device_subscriptions("My Tenant", pool=pool).parsed():
    print(device.serial, device.end_time(), device.days_remaining())
```

See the [documentation](https://aruba-client.readthedocs.io) for full API reference.
