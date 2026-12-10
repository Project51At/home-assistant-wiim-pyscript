## @file			src/pyscript/scripts/wiim/wiim_transfer.py
# @brief			Transfer supported WiiM playback between players.
# @details			Amazon-format queues are delegated to pyscript.wiim_transfer_amazon.
# Radio streams are restarted with available station artwork. Other queues are recreated using
# pywiim with track metadata and artwork. If a queue is unavailable, the
# current track is transferred instead. Playback position is not synchronized.
# Target playback and available artwork are checked up to 15 times for radio
# and 20 times for queues, with a one-second interval plus network request time.
# Other sources are rejected. A target that is a group slave leaves its
# group; a group master keeps its group. The target is stopped before transfer.
# The local WiiM HTTP API uses HTTPS without certificate or hostname verification;
# UPnP uses unencrypted HTTP on port 49152. Device identity and UPnP traffic are not
# protected from network attackers; use only on a trusted network. See README.md.
#
# @warning			A failure after changing the target does not restore its previous
# playback. The source is changed only after target playback is confirmed.
#
# @code{.yaml}
# action: pyscript.wiim_transfer
# data: {source: media_player.wiim_werkraum, target: media_player.wiim_schlafzimmer, sourceAction: stop, targetAction: play}
# response_variable: result
# @endcode

"""Dispatch WiiM transfers to the appropriate supported playback method."""

from homeassistant.helpers import entity_registry

from wiim_common import operationLock, validateWiiMEntity


transferLock = operationLock


## @brief			Classify the current playback as radio or queue format.
# @param sourceIp	Local IPv4 address of the source player.
# @return			Playback kind, selected from metadata and queue format.
@pyscript_executor
def identifySource(sourceIp: str) -> str:
	import html
	import ipaddress
	import json
	import ssl
	import urllib.error
	import urllib.request
	import xml.etree.ElementTree as elementTree

	address = ipaddress.IPv4Address(sourceIp)
	if not address.is_private or address.is_loopback or address.is_link_local:
		raise ValueError(f"Only local IPv4 device addresses are allowed: {sourceIp}")
	tls = ssl._create_unverified_context()
	try:
		with urllib.request.urlopen(
			f"https://{sourceIp}/httpapi.asp?command=getPlayerStatusEx",
			context=tls,
			timeout=10,
		) as response:
			status = json.load(response)
	except (urllib.error.URLError, TimeoutError) as exc:
		raise RuntimeError(f"HTTP API {sourceIp} getPlayerStatusEx failed: {exc}") from exc
	if status.get("status") != "play":
		raise RuntimeError("The source is not playing.")

	transportService = "urn:schemas-upnp-org:service:AVTransport:1"
	queueService = "urn:schemas-wiimu-com:service:PlayQueue:1"

	## @brief			Execute a WiiM UPnP SOAP action.
	# @param service	UPnP service URN.
	# @param action		SOAP action name.
	# @param arguments	Action input names and values.
	# @return			Parsed SOAP response root.
	def soap(service, action, arguments):
		path = "PlayQueue1" if service == queueService else "rendertransport1"
		args = "".join(f"<{key}>{html.escape(str(value))}</{key}>" for key, value in arguments.items())
		body = (
			'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
			f'<s:Body><u:{action} xmlns:u="{service}">{args}</u:{action}>'
			"</s:Body></s:Envelope>"
		).encode("utf-8")
		request = urllib.request.Request(
			f"http://{sourceIp}:49152/upnp/control/{path}",
			data=body,
			headers={
				"Content-Type": 'text/xml; charset="utf-8"',
				"SOAPACTION": f'"{service}#{action}"',
			},
			method="POST",
		)
		try:
			with urllib.request.urlopen(request, timeout=15) as response:
				root = elementTree.fromstring(response.read())
		except urllib.error.HTTPError as exc:
			payload = exc.read().decode("utf-8", errors="replace")
			raise RuntimeError(
				f"UPnP {sourceIp} {action} failed with HTTP {exc.code}: {payload}"
			) from exc
		except (urllib.error.URLError, TimeoutError) as exc:
			raise RuntimeError(f"UPnP {sourceIp} {action} connection failed: {exc}") from exc
		fault = root.find(".//{http://schemas.xmlsoap.org/soap/envelope/}Fault")
		if fault is not None:
			raise RuntimeError(f"UPnP {sourceIp} {action} returned a SOAP fault.")
		return root

	position = soap(transportService, "GetPositionInfo", {"InstanceID": 0})
	metadata = position.findtext(".//{*}TrackMetaData")
	if metadata:
		try:
			track = elementTree.fromstring(metadata)
		except elementTree.ParseError:
			track = None
		if track is not None:
			mediaClass = track.findtext(".//{*}class", "").lower()
			if mediaClass.endswith("audiobroadcast"):
				return "radio"

	# A WiiM-native Amazon queue has SearchUrl and ordered Id/URL entries.
	# Other queue formats use the general queue transfer path.
	try:
		queueResponse = soap(queueService, "BrowseQueue", {"QueueName": "CurrentQueue"})
		context = queueResponse.findtext(".//{*}QueueContext")
		if context:
			queue = elementTree.fromstring(context)
			tracks = queue.find("Tracks")
			searchUrl = queue.findtext("./ListInfo/SearchUrl")
			if (
				searchUrl
				and tracks is not None
				and len(tracks) > 0
				and all(node.findtext("Id") and node.findtext("URL") for node in tracks)
			):
				return "amazon_queue"
			return "queue"
	except (RuntimeError, elementTree.ParseError) as exc:
		raise RuntimeError(f"Could not classify the source queue; transfer was not started: {exc}") from exc
	raise RuntimeError("Could not classify the source queue; transfer was not started.")


## @brief				Transfer a radio stream and its available station metadata.
# @param sourceIp		Local IPv4 address of the source player.
# @param targetIp		Local IPv4 address of the target player.
# @param sourceAction	Action after target playback: stop, pause, keep or play.
# @param targetAction	Target action; currently only play is supported.
# @param transferProgress	Optional shared flags for commands sent to either player.
# @return				Transfer details and the confirmed target position.
@pyscript_executor
def transferRadio(
	sourceIp: str, targetIp: str, sourceAction: str, targetAction: str,
	transferProgress: dict = None,
) -> dict:
	import html
	import ipaddress
	import json
	import logging
	import ssl
	import time
	import urllib.error
	import urllib.parse
	import urllib.request
	import xml.etree.ElementTree as elementTree

	if sourceAction not in ("stop", "pause", "keep", "play"):
		raise ValueError(f"Invalid source action: {sourceAction}")
	if targetAction != "play":
		raise ValueError(f"Invalid target action: {targetAction}")
	for ip in (sourceIp, targetIp):
		address = ipaddress.IPv4Address(ip)
		if not address.is_private or address.is_loopback or address.is_link_local:
			raise ValueError(f"Only local IPv4 device addresses are allowed: {ip}")
	if sourceIp == targetIp:
		raise ValueError("Source and target must be different devices.")

	transportService = "urn:schemas-upnp-org:service:AVTransport:1"
	playbackChecks = 15
	playbackCheckInterval = 1
	logger = logging.getLogger("custom_components.pyscript.wiim_transfer")
	logger.debug("Starting radio transfer from %s to %s", sourceIp, targetIp)

	## @brief			Read or execute a local WiiM HTTP API command.
	# @param ip			Local IPv4 address of the player.
	# @param command	WiiM API command.
	# @return			Decoded response body.
	def httpApi(ip, command):
		url = f"https://{ip}/httpapi.asp?command={command}"
		if transferProgress is not None:
			if ip == targetIp and command in ("multiroom:Ungroup", "setPlayerCmd:stop"):
				transferProgress["target_action_started"] = True
			if ip == sourceIp and command.startswith("setPlayerCmd:"):
				transferProgress["source_action_started"] = True
		try:
			with urllib.request.urlopen(
				url, context=ssl._create_unverified_context(), timeout=10
			) as response:
				return response.read().decode("utf-8")
		except (urllib.error.URLError, TimeoutError) as exc:
			raise RuntimeError(f"HTTP API {ip} {command} failed: {exc}") from exc

	## @brief		Leave a multiroom group when the target is a slave.
	# @param ip		Local IPv4 address of the target player.
	# @return		None when the target is not a slave.
	def ungroupTarget(ip):
		def isStandalone():
			device = json.loads(httpApi(ip, "getStatusEx"))
			group = json.loads(httpApi(ip, "multiroom:getSlaveList"))
			try:
				slaves = int(group["slaves"])
			except (KeyError, TypeError, ValueError) as exc:
				raise RuntimeError(f"WiiM {ip} group status is unclear.") from exc
			return device.get("group") == "0" and not device.get("master_ip") and slaves == 0

		device = json.loads(httpApi(ip, "getStatusEx"))
		groupRole = device.get("group")
		if groupRole == "0" and not device.get("master_ip"):
			return
		if groupRole != "1" and not device.get("master_ip"):
			raise RuntimeError(f"WiiM {ip} group role is unclear.")
		result = httpApi(ip, "multiroom:Ungroup").strip()
		if result.lower() != "ok":
			raise RuntimeError(f"Could not remove target WiiM {ip} from its group: {result}")
		for _ in range(10):
			if isStandalone():
				return
			time.sleep(0.5)
		raise RuntimeError(f"WiiM {ip} remained grouped after the ungroup command.")

	## @brief			Execute an AVTransport action.
	# @param ip			Local IPv4 address of the player.
	# @param action		UPnP action name.
	# @param arguments	Action arguments.
	# @return			Parsed SOAP response.
	def soap(ip, action, arguments):
		args = "".join(f"<{key}>{html.escape(str(value))}</{key}>" for key, value in arguments.items())
		body = (
			'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
			f'<s:Body><u:{action} xmlns:u="{transportService}">{args}</u:{action}>'
			"</s:Body></s:Envelope>"
		).encode("utf-8")
		request = urllib.request.Request(
			f"http://{ip}:49152/upnp/control/rendertransport1",
			data=body,
			headers={
				"Content-Type": 'text/xml; charset="utf-8"',
				"SOAPACTION": f'"{transportService}#{action}"',
			},
			method="POST",
		)
		try:
			with urllib.request.urlopen(request, timeout=15) as response:
				root = elementTree.fromstring(response.read())
		except urllib.error.HTTPError as exc:
			payload = exc.read().decode("utf-8", errors="replace")
			raise RuntimeError(
				f"UPnP {ip} {action} failed with HTTP {exc.code}: {payload}"
			) from exc
		except (urllib.error.URLError, TimeoutError) as exc:
			raise RuntimeError(f"UPnP {ip} {action} connection failed: {exc}") from exc
		fault = root.find(".//{http://schemas.xmlsoap.org/soap/envelope/}Fault")
		if fault is not None:
			raise RuntimeError(f"UPnP {ip} {action} returned a SOAP fault.")
		return root

	## @brief		Read the current transport stream URI.
	# @param ip		Local IPv4 address of the player.
	# @return		Current track URI.
	def trackUri(ip):
		root = soap(ip, "GetPositionInfo", {"InstanceID": 0})
		return root.findtext(".//TrackURI")

	source = json.loads(httpApi(sourceIp, "getPlayerStatusEx"))
	if source.get("status") != "play":
		raise RuntimeError("The source is not playing.")

	sourcePosition = soap(sourceIp, "GetPositionInfo", {"InstanceID": 0})
	uri = sourcePosition.findtext(".//TrackURI")
	parsed = urllib.parse.urlsplit(uri or "")
	if parsed.scheme not in ("http", "https") or not parsed.hostname:
		raise RuntimeError("The radio source did not provide a playable HTTP stream URL.")
	trackMetadata = sourcePosition.findtext(".//TrackMetaData")
	if not trackMetadata:
		raise RuntimeError("The radio source did not provide stream metadata.")
	try:
		metadataRoot = elementTree.fromstring(trackMetadata)
	except elementTree.ParseError as exc:
		raise RuntimeError("The radio source provided invalid stream metadata XML.") from exc
	mediaClass = metadataRoot.findtext(".//{*}class", "").lower()
	if not mediaClass.endswith("audiobroadcast"):
		raise RuntimeError("The source is not identified as a radio broadcast stream.")
	resource = metadataRoot.find(".//{*}res")
	protocolInfo = resource.get("protocolInfo") if resource is not None else None
	if not protocolInfo:
		raise RuntimeError("The radio source did not provide stream protocol information.")
	metadata = json.loads(httpApi(sourceIp, "getMetaInfo")).get("metaData", {})
	title = metadata.get("subtitle")
	if not title or title == "unknow":
		title = metadata.get("title")
	if not title or title == "unknow":
		title = metadataRoot.findtext(".//{*}title")
	if not title or title == "unknow":
		raise RuntimeError("The radio source did not provide a title.")
	artwork = metadata.get("albumArtURI")
	if not artwork or artwork == "unknow":
		artwork = metadataRoot.findtext(".//{*}albumArtURI")
	if artwork == "unknow":
		artwork = None
	artElement = f"<upnp:albumArtURI>{html.escape(artwork)}</upnp:albumArtURI>" if artwork else ""
	didl = (
		'<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
		'xmlns:dc="http://purl.org/dc/elements/1.1/" '
		'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
		'<item id="0" parentID="0" restricted="1">'
		f"<dc:title>{html.escape(title)}</dc:title>"
		"<upnp:class>object.item.audioItem.audioBroadcast</upnp:class>"
		f'{artElement}<res protocolInfo="{html.escape(protocolInfo, quote=True)}">{html.escape(uri)}</res>'
		"</item></DIDL-Lite>"
	)

	source = json.loads(httpApi(sourceIp, "getPlayerStatusEx"))
	if source.get("status") != "play" or trackUri(sourceIp) != uri:
		raise RuntimeError("The source stream changed before transfer.")
	ungroupTarget(targetIp)
	stopResult = httpApi(targetIp, "setPlayerCmd:stop").strip()
	if stopResult.lower() != "ok" or json.loads(httpApi(targetIp, "getPlayerStatusEx")).get("status") != "stop":
		raise RuntimeError(f"Could not confirm that the target stopped: {stopResult}")

	logger.debug("Radio stream validation passed; starting target playback")
	soap(targetIp, "SetAVTransportURI", {"InstanceID": 0, "CurrentURI": uri, "CurrentURIMetaData": didl})
	soap(targetIp, "Play", {"InstanceID": 0, "Speed": 1})
	firstPosition = None
	playbackConfirmed = False
	for _ in range(playbackChecks):
		time.sleep(playbackCheckInterval)
		target = json.loads(httpApi(targetIp, "getPlayerStatusEx"))
		if target.get("status") != "play" or trackUri(targetIp) != uri:
			continue
		position = int(target["curpos"])
		if firstPosition is None:
			firstPosition = position
		elif position > firstPosition:
			playbackConfirmed = True
		if playbackConfirmed and (
			not artwork or json.loads(httpApi(targetIp, "getMetaInfo"))["metaData"].get("albumArtURI") == artwork
		):
			break
	else:
		raise RuntimeError("Target playback or station artwork was not confirmed; the source remains active.")

	logger.debug("Radio target playback and available artwork confirmed")
	source = json.loads(httpApi(sourceIp, "getPlayerStatusEx"))
	target = json.loads(httpApi(targetIp, "getPlayerStatusEx"))
	if (
		source.get("status") != "play"
		or trackUri(sourceIp) != uri
		or target.get("status") != "play"
		or trackUri(targetIp) != uri
	):
		raise RuntimeError("Playback changed; the source remains active.")

	if sourceAction != "keep":
		result = httpApi(sourceIp, f"setPlayerCmd:{sourceAction}").strip()
		if result.lower() != "ok":
			raise RuntimeError(f"Source action {sourceAction} was not confirmed: {result}")
		if json.loads(httpApi(sourceIp, "getPlayerStatusEx")).get("status") != sourceAction:
			raise RuntimeError(f"Source action {sourceAction} was accepted, but its status was not confirmed.")
	return {
		"source_stopped": sourceAction == "stop",
		"sourceAction": sourceAction,
		"targetAction": targetAction,
		"type": "tunein",
		"station": title,
		"artwork_transferred": bool(artwork),
		"target_position_ms": int(target["curpos"]),
		"note": "The live stream was restarted; its queue was not transferred.",
	}


## @brief				Transfer a queue or its current track using pywiim.
# @note					Tested with Plex; other vendors may use different queue formats or behavior.
# @param sourceIp		Local IPv4 address of the source player.
# @param targetIp		Local IPv4 address of the target player.
# @param sourceAction	Action after target playback: stop, pause, keep or play.
# @param targetAction	Target action; currently only play is supported.
# @param transferProgress	Optional shared flags for commands sent to either player.
# @return				Transfer details and whether a queue or a single track was transferred.
@pyscript_executor
def transferQueue(
	sourceIp: str, targetIp: str, sourceAction: str, targetAction: str,
	transferProgress: dict = None,
) -> dict:
	import asyncio
	import ipaddress
	import json
	import logging
	import ssl
	import urllib.error
	import urllib.parse
	import urllib.request
	import xml.etree.ElementTree as elementTree

	from async_upnp_client.exceptions import UpnpError
	from pywiim import Player, WiiMClient
	from pywiim.upnp import UpnpClient

	if sourceAction not in ("stop", "pause", "keep", "play") or targetAction != "play":
		raise ValueError("Invalid source or target action.")
	for ip in (sourceIp, targetIp):
		address = ipaddress.IPv4Address(ip)
		if not address.is_private or address.is_loopback or address.is_link_local:
			raise ValueError(f"Only local IPv4 device addresses are allowed: {ip}")
	if sourceIp == targetIp:
		raise ValueError("Source and target must be different devices.")
	playbackChecks = 20
	playbackCheckInterval = 1
	logger = logging.getLogger("custom_components.pyscript.wiim_transfer")
	logger.debug("Starting queue transfer from %s to %s", sourceIp, targetIp)

	## @brief			Execute a local WiiM HTTP API command.
	# @param ip			Local IPv4 address of the player.
	# @param command	WiiM API command.
	# @return			Decoded response body.
	def httpApi(ip, command):
		if transferProgress is not None:
			if ip == targetIp and command in ("multiroom:Ungroup", "setPlayerCmd:stop"):
				transferProgress["target_action_started"] = True
			if ip == sourceIp and command.startswith("setPlayerCmd:"):
				transferProgress["source_action_started"] = True
		try:
			with urllib.request.urlopen(
				f"https://{ip}/httpapi.asp?command={command}",
				context=ssl._create_unverified_context(),
				timeout=10,
			) as response:
				return response.read().decode("utf-8")
		except (urllib.error.URLError, TimeoutError) as exc:
			raise RuntimeError(f"HTTP API {ip} {command} failed: {exc}") from exc

	## @brief		Leave a multiroom group when the target is a slave.
	# @param ip		Local IPv4 address of the target player.
	# @return		None when the target is not a slave.
	async def ungroupTarget(ip):
		def isStandalone():
			device = json.loads(httpApi(ip, "getStatusEx"))
			group = json.loads(httpApi(ip, "multiroom:getSlaveList"))
			try:
				slaves = int(group["slaves"])
			except (KeyError, TypeError, ValueError) as exc:
				raise RuntimeError(f"WiiM {ip} group status is unclear.") from exc
			return device.get("group") == "0" and not device.get("master_ip") and slaves == 0

		device = json.loads(httpApi(ip, "getStatusEx"))
		groupRole = device.get("group")
		if groupRole == "0" and not device.get("master_ip"):
			return
		if groupRole != "1" and not device.get("master_ip"):
			raise RuntimeError(f"WiiM {ip} group role is unclear.")
		result = httpApi(ip, "multiroom:Ungroup").strip()
		if result.lower() != "ok":
			raise RuntimeError(f"Could not remove target WiiM {ip} from its group: {result}")
		for _ in range(10):
			if isStandalone():
				return
			await asyncio.sleep(0.5)
		raise RuntimeError(f"WiiM {ip} remained grouped after the ungroup command.")

	## @brief			Extract comparable media fields from DIDL metadata.
	# @param metadata	DIDL-Lite metadata string.
	# @return			Tuple of title, artist, album, and artwork.
	def mediaFields(metadata):
		root = elementTree.fromstring(metadata)
		return tuple(
			root.findtext(f".//{{*}}{field}") or ""
			for field in ("title", "artist", "album", "albumArtURI")
		)

	## @brief			Validate that a media URI is an HTTP(S) URL.
	# @param uri		Media URI to validate.
	# @return			None when the URL is playable.
	def requirePlayableUrlLocal(uri):
		parsed = urllib.parse.urlsplit(uri or "")
		if parsed.scheme not in ("http", "https") or not parsed.hostname:
			raise RuntimeError("The source did not provide a playable HTTP stream URL.")

	## @brief				Parse a WiiM QueueContext into normalized track records.
	# @param queueContext	QueueContext XML returned by BrowseQueue.
	# @return				Track tuples containing URL, metadata, and comparable fields.
	def parseQueueContextLocal(queueContext):
		if not queueContext:
			return []
		try:
			root = elementTree.fromstring(queueContext)
		except elementTree.ParseError as exc:
			raise RuntimeError("WiiM QueueContext is not valid XML.") from exc
		trackNodes = root.find("Tracks")
		if trackNodes is None:
			raise RuntimeError("WiiM QueueContext has no Tracks element.")
		tracks = []
		for node in trackNodes:
			uri = node.findtext("URL")
			metadata = node.findtext("Metadata")
			if not uri or not metadata:
				raise RuntimeError("WiiM QueueContext contains an incomplete track.")
			requirePlayableUrlLocal(uri)
			tracks.append((uri, metadata, mediaFields(metadata)))
		return tracks

	## @brief	Copy the queue and confirm target playback.
	# @return	Transfer result.
	async def runTransfer():
		# Capture the source identity first; later checks ensure it did not change mid-transfer.
		source = json.loads(httpApi(sourceIp, "getPlayerStatusEx"))
		if source.get("status") != "play":
			raise RuntimeError("The source is not playing.")

		sourceUpnp = await UpnpClient.create(sourceIp, f"http://{sourceIp}:49152/description.xml")
		try:
			targetUpnp = await UpnpClient.create(targetIp, f"http://{targetIp}:49152/description.xml")
			try:
				targetClient = WiiMClient(targetIp)
				try:
					player = Player(targetClient, upnp_client=targetUpnp)
					queueUnavailable = False
					try:
						response = await sourceUpnp.async_call_action(
							"play_queue", "BrowseQueue", {"QueueName": "CurrentQueue"}
						)
					except UpnpError:
						queueUnavailable = True
						response = None
					tracks = []
					if response is not None:
						tracks = parseQueueContextLocal(response.get("QueueContext"))
						queueUnavailable = not tracks

					position = await sourceUpnp.get_position_info()
					currentUri = position.get("TrackURI")
					currentMetadata = position.get("TrackMetaData")
					requirePlayableUrlLocal(currentUri)
					if not currentMetadata:
						raise RuntimeError("The current queue track has no metadata.")
					currentFields = mediaFields(currentMetadata)
					if not currentFields[0]:
						raise RuntimeError("The current queue track has no title.")

					index = None
					if tracks:
						try:
							indexResponse = await sourceUpnp.async_call_action(
								"play_queue", "GetQueueIndex", {"QueueName": "CurrentQueue"}
							)
						except UpnpError:
							tracks = []
							queueUnavailable = True
						else:
							index = int(indexResponse["CurrentIndex"])
							if (
								not 1 <= index <= len(tracks)
								or int(position["Track"]) != index
								or tracks[index - 1][0] != currentUri
							):
								raise RuntimeError("The source queue or track changed before transfer.")
							currentFields = tracks[index - 1][2]

					source = json.loads(httpApi(sourceIp, "getPlayerStatusEx"))
					target = json.loads(httpApi(targetIp, "getPlayerStatusEx"))
					latest = await sourceUpnp.get_position_info()
					if source.get("status") != "play" or latest.get("TrackURI") != currentUri:
						raise RuntimeError("The source playback changed before transfer.")
					await ungroupTarget(targetIp)
					stopResult = httpApi(targetIp, "setPlayerCmd:stop").strip()
					if stopResult.lower() != "ok" or json.loads(httpApi(targetIp, "getPlayerStatusEx")).get("status") != "stop":
						raise RuntimeError(f"Could not confirm that the target stopped: {stopResult}")

					# Rebuild and verify the whole queue when BrowseQueue is available.
					if tracks:
						logger.debug("Rebuilding queue with %s tracks", len(tracks))
						await player.clear_playlist()
						for uri, metadata, _ in tracks:
							await player.add_to_queue(uri, metadata=metadata)
						copied = await targetUpnp.async_call_action(
							"play_queue", "BrowseQueue", {"QueueName": "CurrentQueue"}
						)
						copiedNodes = elementTree.fromstring(copied["QueueContext"]).find("Tracks")
						if copiedNodes is None or len(copiedNodes) != len(tracks):
							raise RuntimeError("The target queue count does not match; the source remains active.")
						for node, (uri, _, fields) in zip(copiedNodes, tracks):
							metadata = node.findtext("Metadata")
							if node.findtext("URL") != uri or not metadata or mediaFields(metadata) != fields:
								raise RuntimeError("The target queue metadata does not match; the source remains active.")
						latest = await sourceUpnp.get_position_info()
						if latest.get("TrackURI") != currentUri or int(latest["Track"]) != index:
							raise RuntimeError("The source track changed; the source remains active.")
						latestQueue = await sourceUpnp.async_call_action(
							"play_queue", "BrowseQueue", {"QueueName": "CurrentQueue"}
						)
						latestNodes = elementTree.fromstring(latestQueue["QueueContext"]).find("Tracks")
						if latestNodes is None or [
							(node.findtext("URL"), node.findtext("Metadata")) for node in latestNodes
						] != [(uri, metadata) for uri, metadata, _ in tracks]:
							raise RuntimeError("The source queue changed; the source remains active.")
						source = json.loads(httpApi(sourceIp, "getPlayerStatusEx"))
						target = json.loads(httpApi(targetIp, "getPlayerStatusEx"))
						if source.get("status") != "play":
							raise RuntimeError("The source playback changed; the source remains active.")
						if target.get("status") not in ("stop", "none"):
							raise RuntimeError("The target status changed; the source remains active.")
						await player.play_queue(index - 1)
					else:
						logger.debug("Queue unavailable or incomplete; transferring current track")
						await targetUpnp.async_call_action(
							"av_transport",
							"SetAVTransportURI",
							{"InstanceID": 0, "CurrentURI": currentUri, "CurrentURIMetaData": currentMetadata},
						)
						await targetUpnp.async_call_action("av_transport", "Play", {"InstanceID": 0, "Speed": "1"})

					# Confirm the target has started the expected track and made progress.
					firstPosition = None
					for _ in range(playbackChecks):
						await asyncio.sleep(playbackCheckInterval)
						target = json.loads(httpApi(targetIp, "getPlayerStatusEx"))
						targetPosition = await targetUpnp.get_position_info()
						if target.get("status") != "play" or targetPosition.get("TrackURI") != currentUri:
							continue

						# Validate target track index matches the source queue position.
						if tracks and index:
							targetTrackIndex = int(targetPosition.get("Track", 0))
							if targetTrackIndex != index:
								logger.debug(
									"Target queue index mismatch; expected %s, got %s. Retrying.",
									index, targetTrackIndex
								)
								continue

						targetMeta = json.loads(httpApi(targetIp, "getMetaInfo"))["metaData"]
						if currentFields[3] and targetMeta.get("albumArtURI") != currentFields[3]:
							continue
						elapsed = int(target["curpos"])
						if firstPosition is None:
							firstPosition = elapsed
						elif elapsed > firstPosition:
							break
					else:
						raise RuntimeError("Target playback or artwork was not confirmed; the source remains active.")

					logger.debug("Queue target playback and available artwork confirmed")
					source = json.loads(httpApi(sourceIp, "getPlayerStatusEx"))
					target = json.loads(httpApi(targetIp, "getPlayerStatusEx"))
					latest = await sourceUpnp.get_position_info()
					targetPosition = await targetUpnp.get_position_info()
					if (
						source.get("status") != "play"
						or latest.get("TrackURI") != currentUri
						or target.get("status") != "play"
						or targetPosition.get("TrackURI") != currentUri
					):
						raise RuntimeError("Playback changed; the source remains active.")

					# Final validation: verify track indices match for queue transfers
					if tracks and index:
						sourceTrackIndex = int(latest.get("Track", 0))
						targetTrackIndex = int(targetPosition.get("Track", 0))
						if sourceTrackIndex != index or targetTrackIndex != index:
							raise RuntimeError(
								f"Queue position verification failed: "
								f"source index {sourceTrackIndex}, target index {targetTrackIndex}, "
								f"expected index {index}. The source remains active."
							)
						logger.debug("Queue indices verified: source=%s, target=%s, expected=%s",
									sourceTrackIndex, targetTrackIndex, index)

					if tracks:
						latestQueue = await sourceUpnp.async_call_action(
							"play_queue", "BrowseQueue", {"QueueName": "CurrentQueue"}
						)
						latestNodes = elementTree.fromstring(latestQueue["QueueContext"]).find("Tracks")
						if latestNodes is None or [
							(node.findtext("URL"), node.findtext("Metadata")) for node in latestNodes
						] != [(uri, metadata) for uri, metadata, _ in tracks]:
							raise RuntimeError("The source queue changed; the source remains active.")
					# Apply the source action only after target playback and queue checks pass.
					if sourceAction != "keep":
						# Pre-action sanity check: verify source position hasn't changed
						if tracks and index:
							preActionPosition = await sourceUpnp.get_position_info()
							preActionIndex = int(preActionPosition.get("Track", 0))
							if preActionIndex != index:
								logger.error(
									"Source index changed before action: expected %s, now at %s. "
									"Aborting to preserve source state.",
									index, preActionIndex
								)
								raise RuntimeError(
									f"Source position changed before action: "
									f"expected index {index}, now at {preActionIndex}. "
									f"Aborting transfer to preserve source state."
								)

						result = httpApi(sourceIp, f"setPlayerCmd:{sourceAction}").strip()
						if result.lower() != "ok":
							raise RuntimeError(f"Source action {sourceAction} was not confirmed: {result}")
						if json.loads(httpApi(sourceIp, "getPlayerStatusEx")).get("status") != sourceAction:
							raise RuntimeError(f"Source action {sourceAction} was accepted, but its status was not confirmed.")
					return {
						"source_stopped": sourceAction == "stop",
						"sourceAction": sourceAction,
						"targetAction": targetAction,
						"type": "queue",
						"transfer": "track" if queueUnavailable else "queue",
						"track_count": len(tracks) if tracks else 1,
						"title": currentFields[0],
						"artwork_transferred": bool(currentFields[3]),
						"note": (
							"The source queue was unavailable; only the current track was transferred."
							if queueUnavailable else "Track position was not synchronized."
						),
					}
				finally:
					await targetClient.close()
			finally:
				await targetUpnp.close()
		finally:
			await sourceUpnp.close()

	return asyncio.run(runTransfer())


## @brief						Dispatch a radio-stream or queue transfer between WiiM entities.
# @param _operation_lock_held 	True when called as part of an operation that owns operationLock.
# @param source					Entity ID of the playing source.
# @param target					Entity ID of the target.
# @param sourceAction			Action after target playback: stop, pause, keep or play.
# @param targetAction			Target action; currently only play is supported.
# @param restoreTargetOnFailure	Attempt to restore the previous target state after a failure.
# @return						Transfer details as the optional service response.
@service(supports_response="optional")
def wiim_transfer(
	source: str,
	target: str,
	sourceAction: str = "stop",
	targetAction: str = "play",
	_operation_lock_held: bool = False,
	restoreTargetOnFailure: bool = False,
):
	"""yaml
	{
		"name": "Transfer WiiM playback",
		"description": "Detects radio streams and queues by playback metadata and queue format. Amazon-format queues use the Amazon transfer path; other queues use the general queue transfer path. A target that is a group slave leaves its group; a group master keeps its group. The target is stopped before transfer.",
		"fields": {
			"source": {
				"name": "Source",
				"required": "true",
				"selector": {
					"entity": {
						"filter": [{"domain": "media_player", "integration": "wiim"}]
					}
				}
			},
			"target": {
				"name": "Target",
				"required": "true",
				"selector": {
					"entity": {
						"filter": [{"domain": "media_player", "integration": "wiim"}]
					}
				}
			},
			"sourceAction": {
				"name": "Source action",
				"default": "stop",
				"selector": {
					"select": {
						"options": [
							"stop",
							"pause",
							"keep",
							"play"
						]
					}
				}
			},
			"targetAction": {
				"name": "Target action",
				"default": "play",
				"selector": {
					"select": {
						"options": [
							"play"
						]
					}
				}
			},
			"restoreTargetOnFailure": {
				"name": "Restore target on failure",
				"description": "Attempt to restore the target if transfer fails before the source action.",
				"default": false,
				"selector": {"boolean": {}}
			}
		}
	}
	"""
	if sourceAction not in ("stop", "pause", "keep", "play") or targetAction != "play":
		raise ValueError("Invalid source or target action.")
	if not isinstance(restoreTargetOnFailure, bool):
		raise ValueError("restoreTargetOnFailure must be a boolean.")
	registry = entity_registry.async_get(hass)
	sourceIp = validateWiiMEntity(source, registry)
	targetIp = validateWiiMEntity(target, registry)
	if sourceIp == targetIp:
		raise ValueError("Source and target must be different devices.")
	lockAcquired = False
	if not _operation_lock_held and not transferLock.acquire(blocking=False):
		raise RuntimeError("A WiiM transfer is already in progress.")
	elif not _operation_lock_held:
		lockAcquired = True
	try:
		playbackKind = identifySource(sourceIp)
		log.debug("WiiM transfer from %s to %s: playback kind %s", source, target, playbackKind)
		if playbackKind == "amazon_queue":
			# Amazon service is implemented in wiim_transfer_amazon.py.
			recoveryOptions = {"restoreTargetOnFailure": True} if restoreTargetOnFailure else {}
			result = service.call(
				"pyscript",
				"wiim_transfer_amazon",
				source=source,
				target=target,
				sourceAction=sourceAction,
				targetAction=targetAction,
				blocking=True,
				return_response=True,
				_operation_lock_held=True,
				**recoveryOptions,
			)
		elif playbackKind in ("radio", "queue"):
			transfer = transferRadio if playbackKind == "radio" else transferQueue
			if restoreTargetOnFailure:
				from wiim_playback import captureTransferTarget, recoverTransferFailure

				saved = captureTransferTarget(source, target, registry)
				progress = {}
				try:
					result = transfer(sourceIp, targetIp, sourceAction, targetAction, progress)
					if not isinstance(result, dict):
						raise RuntimeError("The transfer service did not return a result; check the Pyscript logs.")
				except Exception as exc:
					recoverTransferFailure(exc, progress, saved)
			else:
				result = transfer(sourceIp, targetIp, sourceAction, targetAction)
		else:
			raise RuntimeError(f"Unsupported WiiM playback kind: {playbackKind}.")
		if not isinstance(result, dict):
			raise RuntimeError("The transfer service did not return a result; check the Pyscript logs.")
		log.info("WiiM transfer completed: %s", result)
		return result
	finally:
		if lockAcquired:
			transferLock.release()
