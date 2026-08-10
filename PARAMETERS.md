# URL Checker Configuration Parameters

This document explains the parameters configured in the `urls.json` file for the URL Health Checker (`checker.py`).

The configuration file contains a single root key `check_points`, which is an array of check-point configurations. Each check-point configuration object supports the following parameters:

---

### `name`
* **Type:** `string` (Required)
* **Description:** A human-readable identifier for the service or endpoint. This name is used in log messages and Telegram notifications.

### `url`
* **Type:** `string` (Required)
* **Description:** The full HTTP or HTTPS URL to monitor (e.g., `https://api.example.com/health`).

### `method`
* **Type:** `string` (Optional)
* **Default:** `"GET"`
* **Description:** The HTTP request method to use (e.g., `GET`, `POST`, `HEAD`). It is handled case-insensitively.

### `interval`
* **Type:** `integer` (Optional)
* **Default:** `60`
* **Description:** The timing interval, in seconds, to wait between successive health check requests for this endpoint.

### `timeout`
* **Type:** `number` (Optional)
* **Default:** `10`
* **Description:** The connection/response timeout duration, in seconds, for the HTTP request.

### `expected_status_code`
* **Type:** `integer` (Required)
* **Description:** The HTTP status code indicating a successful request (e.g., `200`). Any other status code is treated as a check failure.

### `expected_response_body`
* **Type:** `string` (Optional)
* **Description:** The expected content returned by the server. 
  - If the string is valid JSON, the checker compares it against the JSON-decoded response payload.
  - If the string is plain text, the checker performs a trimmed string comparison against the raw response body.
  - This check is ignored if `just_check_status` is configured to `true`.

### `just_check_status`
* **Type:** `boolean` (Optional)
* **Default:** `false`
* **Description:** If set to `true`, the check will ignore `expected_response_body` validation and only verify whether the returned HTTP status code matches `expected_status_code`.

### `just_send_status`
* **Type:** `boolean` (Optional)
* **Default:** `false`
* **Description:** Controls the level of detail sent in failure notifications:
  - If `true`, the failure notification is kept brief, only reporting the endpoint's name and the actual HTTP status code.
  - If `false`, the notification includes full failure details (e.g., response body preview and connection error details).
