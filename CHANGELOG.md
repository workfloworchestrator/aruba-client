# Changelog

All notable changes to `aruba-client`. Versions are the git tags and GitHub releases; release
notes for each version are also on the [releases page](https://github.com/workfloworchestrator/aruba-client/releases).

## 0.5.0 (unreleased)

### Added

- **License per device**: `get_device_subscriptions(customer_name, *, pool=None)` returns one `DeviceSubscriptions` per GreenLake device of the tenant (serial, MAC, name, model, device type) with the subscriptions it consumes, so a caller can store the license end date on each AP.
  - `DeviceSubscriptions.current()` is the subscription with the latest end (a renewed device lists the old and the new one); `end_time()`, `days_remaining()` and `is_expired()` follow it.
  - `pool` takes the raw rows of `get_msp_subscriptions()`, so a caller walking all tenants fetches the pool once.
- New models `DeviceSubscription` and `DeviceSubscriptions` in `aruba_client.schema`.

### Changed

- `get_subscriptions` and `get_device_subscriptions` share one helper for the tenant's device inventory. Behaviour is unchanged.

[Full diff](https://github.com/workfloworchestrator/aruba-client/compare/0.4.0...0.5.0)

## 0.4.0 (2026-12-09)

### Added

- **License (subscription) expiry per tenant**, via the new `aruba_client.subscriptions` module:
  - `get_subscriptions(customer_name)`: the GreenLake subscriptions used by a tenant's devices. Each one comes with its device count, device types and end date. The soonest-ending is listed first.
  - `get_expiring_subscriptions(customer_name, within_days=90)`: the subscriptions that end within the given number of days, including ones that have already expired.
  - `get_msp_subscriptions()`: every subscription in the MSP pool, including ones no device uses.
- New models in `aruba_client.schema`:
  - `Subscription`: sku, status, type, tier, quantity, whether it is an evaluation license, start and end time.
  - `TenantSubscription`: device count, device types and the matching pool entry. It has `days_remaining()` and `is_expired()`.
- A "License expiry" section in the README and in the docs.

### Changed

- `get_central_client` and `get_msp_tenant_names` now share one helper (`_msp_token_from_config`) to check the MSP settings and get the token. Their behaviour is unchanged.

### Notes

- These calls use the existing MSP credentials. The MSP API client needs the `ccs.subscription-management.subscription.read` permission; a 403 error names it.
- In an MSP setup, subscriptions exist only at the MSP workspace level. A tenant-exchanged token gets `401 HPE_GL_DM_INVALID_ACCOUNT`.
- Subscriptions are linked to a tenant through the GreenLake device inventory (`tenantWorkspaceId`), not through the free-text subscription `tags`.
- A subscription can be shared by several tenants. `device_count` counts only the given tenant's devices.
- Timestamps are timezone-aware: a timestamp without an offset, or a naive `now`, is read as UTC.

[Full diff](https://github.com/workfloworchestrator/aruba-client/compare/0.3.0...0.4.0)

## 0.3.0 (2026-12-04)

New **UXI (User Experience Insight)** module for reading UXI sensors and groups, and an upgrade to **pycentral 2.0a27**.

### Added

- **`aruba_client.uxi`**: a client for the UXI sensor API (`networking-uxi/v1alpha1`).
  - `UxiClient` is a bearer-token client for one region (`us-production` / `eu-production`). It follows cursor pagination and turns errors into one-line `ArubaClientError` messages, e.g. `UXI GET /groups failed (403 HPE_GL_ERROR_FORBIDDEN): ...`. `429`, `5xx` and connection errors are retried with backoff. The token is never logged or shown in `repr`.
  - `get_uxi_client()` gets a token with client_credentials using the new `ARUBA_UXI_*` settings (`UxiConfig`).
  - Getters: `get_groups`, `get_sensors`, `get_sensor_group_assignments`, `get_sensor_status`.
  - `find_group()` and `get_group_sensors()` go from a Central site name to its sensors. `UxiGroupNotFoundError` is raised when no group matches.
  - Typed models: `UxiGroup`, `UxiGroupRegistry`, `UxiSensor`, `UxiSensorGroupAssignment`, `UxiSensorIssue`, `UxiSensorStatus`.
- New environment variables:

  | Variable | Required | Default |
  |---|---|---|
  | `ARUBA_UXI_CLIENT_ID` | yes | – |
  | `ARUBA_UXI_CLIENT_SECRET` | yes | – |
  | `ARUBA_UXI_REGION` | yes (`us-production` / `eu-production`) | – |
  | `ARUBA_UXI_OAUTH_TOKEN_URL` | no | `https://sso.common.cloud.hpe.com/as/token.oauth2` |
  | `ARUBA_UXI_BASE_URL` | no | `https://api.capenetworks.com/networking-uxi/v1alpha1` |

> **Note:** UXI does not accept the Aruba Central MSP token or tenant-exchanged tokens. It needs its own GreenLake API client for the "User Experience Insight" service. That client only reaches the dashboard of the workspace it was created in, so you need one per dashboard, and `ARUBA_UXI_REGION` must match the dashboard's region.

### Changed

- **pycentral 2.0a22 → 2.0a27.** The pycentral modules aruba-client uses (`new_monitoring`, `base`, `utils.monitoring_utils`) did not change, so the public API stays the same. The breaking changes in pycentral 2.0a26/2.0a27 only affect `scopes`, `profiles` and `streaming`, which aruba-client does not use.
- **oauthlib ≥ 4.0** is now required, through pycentral (security fix). Projects that pin `oauthlib<4` must upgrade.
- The httpx retry helper moved to `aruba_client._http`, so the UXI module can share it with the Central client. Import paths and behaviour are unchanged.

### Security

- Docs build: pymdown-extensions moved from 10.x to 13.x to fix PYSEC-2026-3609 and PYSEC-2026-3654. mkdocs-material is now ≥ 9.7.7. This affects the docs build only, not the installed package.

### Internal

- pycentral mocks in the tests now keep the real function signatures, so a renamed or removed pycentral parameter makes the tests fail.
- New contract tests (`tests/test_pycentral_contract.py`) check the URL and query parameters pycentral sends for every wrapper.

[Full diff](https://github.com/workfloworchestrator/aruba-client/compare/0.2.2...0.3.0)

## 0.2.2 (2026-11-23)

### Fixed

- Access points are now listed from `network-monitoring/v1/devices` (filtered on `deviceType eq ACCESS_POINT`) instead of `network-monitoring/v1/aps`, which silently left out part of the APs (about 7% across SURF tenants). This affects `get_new_central_aps` and `devices.get_access_points` ([#10](https://github.com/workfloworchestrator/aruba-client/pull/10)).

### Changed

- Listed `AccessPoint`s no longer carry `client_count`, `wlan_count` or `public_ipv4`. Use `get_access_point_detail` for those.

[Full diff](https://github.com/workfloworchestrator/aruba-client/compare/0.2.1...0.2.2)

## 0.2.1 (2026-11-16)

### Fixed

- `get_new_central_site_configs` failed for every tenant: Aruba removed `network-config/v1alpha1/sites` (it now returns `400 HPE_GL_ERROR_BAD_REQUEST`). The client now calls `network-config/v1/sites`, which returns the same payload, so `SiteConfig` and `SiteRegistry.enrich_addresses` work unchanged.

### Docs

- Corrected the `ARUBA_GREENLAKE_OAUTH_URL` example to `https://global.api.greenlake.hpe.com/authorization/v2/oauth2`.
- Token TTL note: GreenLake now issues 15-minute tokens; the cache already follows `expires_in`.

### Dependencies

- h2 4.4.0 → 4.4.1, urllib3 2.7.0 → 2.8.0, certifi 2026.7.22 → 2026.10.19.

All other endpoints were verified against live data on multiple tenants, with no other changes needed.

[Full diff](https://github.com/workfloworchestrator/aruba-client/compare/0.2.0...0.2.1)

## 0.2.0 (2026-07-28)

### Added

- `ArubaCustomerNotFoundError`, a subclass of `ArubaClientError`, is raised when a customer name doesn't match any MSP-managed tenant. Existing `except ArubaClientError` handlers keep working ([#3](https://github.com/workfloworchestrator/aruba-client/pull/3)).

### Internal

- The tests workflow now uses uv, and `uv.lock` is committed.

[Full diff](https://github.com/workfloworchestrator/aruba-client/compare/0.1.0...0.2.0)

## 0.1.0 (2026-07-14)

First release: `aruba-client` extracted as a standalone package.

- Aruba Central client using **MSP token exchange** (RFC 8693): one set of MSP credentials reaches every tenant workspace, without per-tenant API keys. `get_central_client(customer_name)` resolves the tenant through the GreenLake MSP tenants API; `get_msp_tenant_names()` lists the tenants.
- Configuration from `ARUBA_*` environment variables (`ArubaConfig`).
- Wrappers for sites (`get_new_central_sites`, `get_new_central_site_configs`) and access points (`get_new_central_aps`), plus the `devices`, `clients`, `switches` and `gateways` modules.
- Typed pydantic models, returned in a `CentralResponse` that keeps both the raw payload (`.raw`) and a lazily parsed model (`.parsed()`).
- Retry with backoff on transient GreenLake errors.
- Docs on Read the Docs, and publishing to PyPI through GitHub releases with trusted publishing.
