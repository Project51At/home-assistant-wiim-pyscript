## @file		src/pyscript/modules/wiim_common.py
# @brief		Shared WiiM validation, operation locking, and transport helpers.
# @details		Provides common HA entity checks and synchronous HTTP/UPnP operations for WiiM services.

"""Shared validation, operation locking, and WiiM HTTP/UPnP transport helpers."""

import ipaddress
import threading


## @brief		Lock shared by every multi-step WiiM operation.
# @details		Prevents transfers, doorbell playback, and group changes from overlapping.
operationLock = threading.Lock()


## @brief					Validate a registered and available WiiM media player.
# @param entityId			Home Assistant media_player entity ID.
# @param registry			Home Assistant entity registry.
# @param requireAvailable	Require a state other than unknown or unavailable.
# @return					Validated private IPv4 address from the entity attributes.
# @throws					ValueError when the entity, integration, availability, or address is invalid.
def validateWiiMEntity(entityId: str, registry, requireAvailable: bool = True) -> str:
	"""Validate a registered WiiM media player and return its local IPv4 address."""
	if not isinstance(entityId, str) or not entityId.startswith("media_player."):
		raise ValueError(f"Invalid WiiM media player entity ID: {entityId}")
	entry = registry.async_get(entityId)
	if entry is None or entry.platform != "wiim":
		raise ValueError(f"{entityId} is not a registered WiiM integration entity.")
	attributes = state.getattr(entityId)
	if attributes is None:
		raise ValueError(f"WiiM player {entityId} was not found in Home Assistant.")
	if requireAvailable and state.get(entityId) in ("unknown", "unavailable", None):
		raise ValueError(f"WiiM player {entityId} is not available.")
	return validateLocalIPv4(attributes.get("ip_address"), entityId)


## @brief			Validate a private, routable IPv4 address for a WiiM device.
# @param value		Address value from the entity attributes or a caller.
# @param entityId	Entity label used in validation errors.
# @return			Canonical IPv4 address string.
# @throws			ValueError when the value is not a private IPv4 device address.
def validateLocalIPv4(value: str, entityId: str = "WiiM device") -> str:
	"""Validate a device address as a private, non-loopback IPv4 address."""
	try:
		address = ipaddress.IPv4Address(value)
	except (ipaddress.AddressValueError, TypeError) as exc:
		raise ValueError(f"{entityId} must have a valid IPv4 ip_address attribute.") from exc
	if not address.is_private or address.is_loopback or address.is_link_local:
		raise ValueError(f"{entityId} must use a private local IPv4 address: {value}")
	return str(address)


## @brief			Call a WiiM device's local HTTP API.
# @details			HTTPS certificate and hostname verification are disabled because a tested
# device used a self-signed certificate that did not match its IP. Traffic is encrypted but
# the device is not authenticated; use only on a trusted network.
# @param ip			Validated local IPv4 address of the device.
# @param command	WiiM HTTP API command.
# @return			Decoded UTF-8 response body.
# @throws			RuntimeError when the HTTP request fails or times out.
def httpApi(ip: str, command: str) -> str:
	"""Call the local WiiM HTTP API with bounded timeout and consistent errors."""
	import ssl
	import urllib.error
	import urllib.parse
	import urllib.request

	url = f"https://{ip}/httpapi.asp?{urllib.parse.urlencode({'command': command})}"
	try:
		with urllib.request.urlopen(
			url, context=ssl._create_unverified_context(), timeout=10
		) as response:
			return response.read().decode("utf-8")
	except (urllib.error.URLError, TimeoutError) as exc:
		raise RuntimeError(f"HTTP API {ip} {command} failed: {exc}") from exc


## @brief			Execute a WiiM UPnP SOAP action.
# @details			Uses unencrypted HTTP on port 49152. A tested device served its UPnP
# description over HTTP and a TLS handshake on that port timed out. Network traffic can be
# observed or altered; use only on a trusted network.
# @param ip			Validated local IPv4 address of the device.
# @param service	UPnP service URN.
# @param action		SOAP action name.
# @param arguments	Action input names and values.
# @param timeout	Request timeout in seconds.
# @return			Parsed SOAP response root element.
# @throws			RuntimeError for HTTP, connection, timeout, or SOAP-fault errors.
# @throws			elementTree.ParseError when the response body is invalid XML.
def soap(ip: str, service: str, action: str, arguments: dict, timeout: int = 15):
	"""Execute a WiiM SOAP action and return its parsed XML response."""
	import html
	import urllib.error
	import urllib.request
	import xml.etree.ElementTree as elementTree

	path = "PlayQueue1" if "PlayQueue" in service else "rendertransport1"
	args = "".join(
		f"<{key}>{html.escape(str(value))}</{key}>" for key, value in arguments.items()
	)
	body = (
		'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
		f'<s:Body><u:{action} xmlns:u="{service}">{args}</u:{action}>'
		"</s:Body></s:Envelope>"
	).encode("utf-8")
	request = urllib.request.Request(
		f"http://{ip}:49152/upnp/control/{path}",
		data=body,
		headers={
			"Content-Type": 'text/xml; charset="utf-8"',
			"SOAPACTION": f'"{service}#{action}"',
		},
		method="POST",
	)
	try:
		with urllib.request.urlopen(request, timeout=timeout) as response:
			root = elementTree.fromstring(response.read())
	except urllib.error.HTTPError as exc:
		payload = exc.read().decode("utf-8", errors="replace")
		raise RuntimeError(f"UPnP {ip} {action} failed with HTTP {exc.code}: {payload}") from exc
	except (urllib.error.URLError, TimeoutError) as exc:
		raise RuntimeError(f"UPnP {ip} {action} connection failed: {exc}") from exc
	fault = root.find(".//{http://schemas.xmlsoap.org/soap/envelope/}Fault")
	if fault is not None:
		raise RuntimeError(f"UPnP {ip} {action} returned a SOAP fault.")
	return root


## @brief		Remove a WiiM target slave from its group.
# @details		A group master remains grouped; a slave is ungrouped and checked until standalone.
# @param ip		Validated local IPv4 address of the target.
# @return		None after the target is standalone or if it is already a master/standalone.
# @throws		RuntimeError when the group role is unclear or ungrouping is not confirmed.
def ungroupTarget(ip: str):
	"""Detach a target slave; keep a master and its group together."""
	import json
	import time

	device = json.loads(httpApi(ip, "getStatusEx"))
	role = device.get("group")
	if role == "0" and not device.get("master_ip"):
		return
	if role != "1" and not device.get("master_ip"):
		raise RuntimeError(f"WiiM {ip} group role is unclear.")
	result = httpApi(ip, "multiroom:Ungroup").strip()
	if result.lower() != "ok":
		raise RuntimeError(f"Could not remove target WiiM {ip} from its group: {result}")
	for _ in range(10):
		device = json.loads(httpApi(ip, "getStatusEx"))
		group = json.loads(httpApi(ip, "multiroom:getSlaveList"))
		try:
			slaves = int(group["slaves"])
		except (KeyError, TypeError, ValueError) as exc:
			raise RuntimeError(f"WiiM {ip} group status is unclear.") from exc
		if device.get("group") == "0" and not device.get("master_ip") and slaves == 0:
			return
		time.sleep(0.5)
	raise RuntimeError(f"WiiM {ip} remained grouped after the ungroup command.")
