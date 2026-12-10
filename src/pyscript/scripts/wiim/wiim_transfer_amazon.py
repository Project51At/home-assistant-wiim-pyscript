## @file			src/pyscript/scripts/wiim/wiim_transfer_amazon.py
# @brief			Transfer an Amazon Music queue between WiiM players.
# @details			Place this file under /config/pyscript/scripts/wiim/ to register the
# pyscript.wiim_transfer_amazon service. It copies the source QueueContext,
# starts the current track on the target, then applies the selected source
# action after verifying target playback. The source's latest queue index is
# used after preparation; the elapsed position within the track is not synchronized.
#
# The source must be playing Amazon Music with a search URL and track IDs and
# URLs. A grouped target that is a slave leaves its group; a group master
# keeps its group and receives the new queue. The target is then stopped
# before transfer. It needs its own Amazon
# Music access; credentials are not transferred.
# The local WiiM HTTP API uses HTTPS without certificate or hostname verification;
# UPnP uses unencrypted HTTP on port 49152. Device identity and UPnP traffic are not
# protected from network attackers; use only on a trusted network. See README.md.
#
# @warning			A failure after modifying the target does not roll back its queue
# or stop playback that has already started.
#
# @code{.yaml}
# action: pyscript.wiim_transfer_amazon
# data: {source: media_player.wiim_kueche, target: media_player.wiim_schlafzimmer, sourceAction: pause, targetAction: play}
# response_variable: result
# @endcode

"""Transfer an Amazon Music queue between two Home Assistant WiiMs."""

from homeassistant.helpers import entity_registry
from wiim_common import (
	operationLock,
	validateWiiMEntity,
)


# Prevent concurrent transfers from changing devices at the same time.
transferLock = operationLock


## @brief					Transfer an Amazon Music queue and apply the selected source action.
# @param sourceIp			Local IPv4 address of the playing source.
# @param targetIp			Local IPv4 address of the target.
# @param lock				Shared lock preventing concurrent transfers.
# @param sourceAction		Action after target playback: stop, pause, keep or play.
# @param targetAction		Target action; currently only play is supported.
# @param lockAlreadyHeld	True when an enclosing service already owns the shared lock.
# @param deferPlayback		Prepare the queue without starting playback; the service starts it.
# @param transferProgress	Optional shared flags for commands sent to either player.
# @return					Transfer details, including track, queue and position information.
@pyscript_executor
def transferQueueAmazon(
	sourceIp: str,
	targetIp: str,
	lock,
	sourceAction: str = "stop",
	targetAction: str = "play",
	lockAlreadyHeld: bool = False,
	deferPlayback: bool = False,
	transferProgress: dict = None,
) -> dict:
	import html
	import ipaddress
	import json
	import ssl
	import time
	import urllib.error
	import urllib.request
	import xml.etree.ElementTree as elementTree

	if sourceAction not in ("stop", "pause", "keep", "play"):
		raise ValueError(f"Invalid source action: {sourceAction}")
	if targetAction != "play":
		raise ValueError(f"Invalid target action: {targetAction}")
	lockAcquired = False
	if not lockAlreadyHeld and not lock.acquire(blocking=False):
		raise RuntimeError("A WiiM queue transfer is already in progress.")
	elif not lockAlreadyHeld:
		lockAcquired = True

	try:
		for ip in (sourceIp, targetIp):
			address = ipaddress.IPv4Address(ip)
			if not address.is_private or address.is_loopback or address.is_link_local:
				raise ValueError(f"Only local IPv4 device addresses are allowed: {ip}")
		if sourceIp == targetIp:
			raise ValueError("Source and target must be different devices.")

		# A tested device used a self-signed certificate that did not match its IP;
		# certificate and hostname verification are disabled for the local API.
		# UPnP SOAP uses HTTP separately on port 49152.
		queueService = "urn:schemas-wiimu-com:service:PlayQueue:1"
		transportService = "urn:schemas-upnp-org:service:AVTransport:1"

		## @brief			Execute a local WiiM HTTP API command.
		# @param ip			Local IPv4 address of the device.
		# @param command	WiiM HTTP API command.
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

		## @brief			Execute a UPnP SOAP action and check for faults.
		# @param ip			Local IPv4 address of the device.
		# @param service	UPnP service URN.
		# @param action		SOAP action name.
		# @param arguments	Mapping of action input names to values.
		# @return			Parsed SOAP response root element.
		def soap(ip, service, action, arguments):
			path = "PlayQueue1" if service == queueService else "rendertransport1"
			args = "".join(
				f"<{key}>{html.escape(str(value))}</{key}>"
				for key, value in arguments.items()
			)
			body = (
				'<?xml version="1.0" encoding="utf-8"?>'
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
				with urllib.request.urlopen(request, timeout=15) as response:
					payload = response.read()
			except urllib.error.HTTPError as exc:
				fault = exc.read().decode("utf-8", errors="replace")
				raise RuntimeError(
					f"UPnP {ip} {action}: HTTP {exc.code}, SOAP error: {fault}"
				) from exc
			except (urllib.error.URLError, TimeoutError) as exc:
				raise RuntimeError(f"UPnP {ip} {action} failed: {exc}") from exc
			root = elementTree.fromstring(payload)
			fault = root.find(".//{http://schemas.xmlsoap.org/soap/envelope/}Fault")
			if fault is not None:
				faultText = elementTree.tostring(fault, encoding="unicode")
				raise RuntimeError(f"UPnP {ip} {action}: {faultText}")
			return root

		## @brief		Read a required nonempty XML element.
		# @param root	XML root element to search.
		# @param name	Element name, independent of namespace.
		# @return		Element text.
		def requiredText(root, name):
			node = root.find(f".//{{*}}{name}")
			if node is None or node.text is None or not node.text.strip():
				raise RuntimeError(f"UPnP response does not contain {name}.")
			return node.text

		## @brief		Read and validate a WiiM queue.
		# @param ip		Local IPv4 address of the device.
		# @param name	Queue name or CurrentQueue.
		# @return		Tuple of XML context, list name, search URL and ordered track ID/URL pairs.
		def queue(ip, name):
			response = soap(ip, queueService, "BrowseQueue", {"QueueName": name})
			# QueueContext is XML embedded in the SOAP response. It contains
			# ListName, SearchUrl and an ordered list of track IDs and URLs.
			context = requiredText(response, "QueueContext")
			playlist = elementTree.fromstring(context)
			nameNode = playlist.find("ListName")
			searchNode = playlist.find("./ListInfo/SearchUrl")
			tracksNode = playlist.find("Tracks")
			if nameNode is None or not nameNode.text or tracksNode is None:
				raise RuntimeError(f"Queue on {ip} does not have a valid list format.")
			if searchNode is None or not searchNode.text:
				raise RuntimeError(f"Queue on {ip} has no SearchUrl.")
			tracks = []
			for track in tracksNode:
				trackId = track.findtext("Id")
				uri = track.findtext("URL")
				if not trackId or not uri:
					raise RuntimeError(f"Queue on {ip} contains an incomplete track.")
				tracks.append((trackId, uri))
			if not tracks:
				raise RuntimeError(f"Queue on {ip} is empty.")
			return context, nameNode.text, searchNode.text, tracks

		## @brief		Read the current queue index.
		# @param ip		Local IPv4 address of the device.
		# @return		Current queue index as an integer.
		def index(ip):
			response = soap(ip, queueService, "GetQueueIndex", {"QueueName": "CurrentQueue"})
			return int(requiredText(response, "CurrentIndex"))

		## @brief		Read the current track and playback position.
		# @param ip		Local IPv4 address of the device.
		# @return		Dictionary with track index, ID, title and relative time.
		def position(ip, allowIncompleteMetadata: bool = False):
			response = soap(ip, transportService, "GetPositionInfo", {"InstanceID": 0})
			# TrackMetaData is also embedded XML; the WiiM track ID is in the
			# song:id element, not in the item's id attribute.
			metadataText = response.findtext(".//{*}TrackMetaData")
			metadata = None
			if metadataText:
				try:
					metadata = elementTree.fromstring(metadataText)
				except elementTree.ParseError:
					if not allowIncompleteMetadata:
						raise RuntimeError("UPnP response contains invalid TrackMetaData.")
			trackId = metadata.findtext(".//{*}id") if metadata is not None else None
			title = metadata.findtext(".//{*}title") if metadata is not None else None
			if not allowIncompleteMetadata and (not trackId or not title):
				raise RuntimeError("UPnP response does not contain complete track metadata.")
			return {
				"index": int(requiredText(response, "Track")),
				"track_id": trackId,
				"title": title,
				"relative_time": requiredText(response, "RelTime"),
			}

		## @brief		Check whether the transport reports playback.
		# @param ip		Local IPv4 address of the device.
		# @return		True when the transport state is PLAYING.
		def playing(ip):
			response = soap(ip, transportService, "GetTransportInfo", {"InstanceID": 0})
			return requiredText(response, "CurrentTransportState") == "PLAYING"

		## @brief		Read the extended player status.
		# @param ip		Local IPv4 address of the device.
		# @return		Decoded player status dictionary.
		def status(ip):
			return json.loads(httpApi(ip, "getPlayerStatusEx"))

		## @brief		Remove the target from its group only when it is a slave.
		# @param ip		Local IPv4 address of the target device.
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

		# Validate the source and prepare the target before copying the queue.
		sourceStatus = status(sourceIp)
		if sourceStatus.get("status") != "play":
			raise RuntimeError("The source is not playing.")
		ungroupTarget(targetIp)
		stopResult = httpApi(targetIp, "setPlayerCmd:stop").strip()
		if stopResult.lower() != "ok" or status(targetIp).get("status") != "stop":
			raise RuntimeError(f"Could not confirm that the target stopped: {stopResult}")
		context, name, searchUrl, tracks = queue(sourceIp, "CurrentQueue")
		# The tested HTTP commands getQueue/getPlayQueue were unknown.
		# UPnP BrowseQueue(CurrentQueue) returned the QueueContext instead;
		# CreateQueue accepted it unchanged on the other WiiM.
		# The new queue was initially readable by ListName, not CurrentQueue.
		soap(targetIp, queueService, "CreateQueue", {"QueueContext": context})
		_, targetName, targetSearch, targetTracks = queue(targetIp, name)
		# Do not rely on CreateQueue's success alone: read back the name,
		# SearchUrl and ordered track IDs and URLs from the target.
		if (targetName, targetSearch, targetTracks) != (name, searchUrl, tracks):
			raise RuntimeError("The copied queue does not match the source.")

		# Verify the current source index, track identity, and playback agree.
		currentIndex = index(sourceIp)
		current = position(sourceIp)
		# In device tests, CurrentIndex and Track matched and were 1-based.
		# In deferred mode, re-read these after queue preparation so a natural
		# track advance does not leave the target detached without playback.
		if not deferPlayback and (
			currentIndex != current["index"]
			or not 1 <= currentIndex <= len(tracks)
			or tracks[currentIndex - 1][0] != current["track_id"]
			or not playing(sourceIp)
		):
			raise RuntimeError("The source track changed during transfer; the source remains active.")
		if deferPlayback:
			_, _, latestSearchUrl, latestTracks = queue(sourceIp, "CurrentQueue")
			latestIndex = index(sourceIp)
			latestSource = position(sourceIp)
			if (
				latestSearchUrl != searchUrl
				or latestTracks != tracks
				or latestIndex != latestSource["index"]
				or not 1 <= latestIndex <= len(tracks)
				or tracks[latestIndex - 1][0] != latestSource["track_id"]
				or status(sourceIp).get("status") != "play"
			):
				raise RuntimeError("The source queue changed or stopped while the target queue was prepared.")
			return {
				"prepared": True,
				"playlist": name,
				"search_url": searchUrl,
				"tracks": tracks,
				"track_count": len(tracks),
				"queue_index": latestIndex,
				"track_id": latestSource["track_id"],
				"title": latestSource["title"],
				"track_uri": tracks[latestIndex - 1][1],
				"source_position_before_action": latestSource["relative_time"],
			}

		soap(
			targetIp,
			queueService,
			"PlayQueueWithIndex",
			{"QueueName": name, "Index": currentIndex},
		)

		# Seek(REL_TIME) returned HTTP 200, but a reliable position jump
		# could not be demonstrated. Do not seek: the target normally starts
		# the track again rather than continuing seamlessly.
		# Require actual progress at the target; acceptance of
		# PlayQueueWithIndex alone does not prove playback.
		# Require target playback to advance on the copied track before touching the source.
		targetFirst = None
		targetSecond = None
		for _ in range(10):
			time.sleep(1)
			target = position(targetIp)
			if target["index"] != currentIndex or target["track_id"] != current["track_id"]:
				continue
			if not playing(targetIp):
				continue
			targetStatus = status(targetIp)
			if targetStatus.get("vendor") != "Prime":
				continue
			seconds = sum(
				int(part) * factor
				for part, factor in zip(target["relative_time"].split(":"), (3600, 60, 1))
			)
			if targetFirst is None:
				targetFirst = seconds
			elif seconds > targetFirst:
				targetSecond = target
				break
		if targetSecond is None:
			raise RuntimeError("Target playback was not confirmed; the source remains active.")

		# Before changing the source, recheck the source queue and playback
		# on both devices. On a mismatch, the source remains active;
		# target playback started in the meantime is not rolled back.
		_, _, currentSearch, currentTracks = queue(sourceIp, "CurrentQueue")
		if currentSearch != searchUrl or currentTracks != tracks:
			raise RuntimeError("The source queue changed; the source remains active.")
		sourceNow = position(sourceIp)
		targetNow = position(targetIp)
		sourceStatus = status(sourceIp)
		targetStatus = status(targetIp)
		if (
			sourceNow["track_id"] != current["track_id"]
			or sourceNow["index"] != currentIndex
			or targetNow["track_id"] != current["track_id"]
			or targetNow["index"] != currentIndex
			or sourceStatus.get("status") != "play"
			or targetStatus.get("status") != "play"
			or targetStatus.get("vendor") != "Prime"
		):
			raise RuntimeError("Playback changed; the source remains active.")

		# The source action is the final state-changing step after all checks succeed.
		if sourceAction != "keep":
			result = httpApi(sourceIp, f"setPlayerCmd:{sourceAction}").strip()
			if result.lower() != "ok":
				raise RuntimeError(f"Source action {sourceAction} was not confirmed: {result}")
			if status(sourceIp).get("status") != sourceAction:
				raise RuntimeError(
					f"Source action {sourceAction} was accepted, but the resulting status was not confirmed."
				)

		return {
			"source_stopped": sourceAction == "stop",
			"sourceAction": sourceAction,
			"targetAction": targetAction,
			"playlist": name,
			"track_count": len(tracks),
			"queue_index": currentIndex,
			"track_id": current["track_id"],
			"title": current["title"],
			"source_position_before_action": sourceNow["relative_time"],
			"target_position": targetNow["relative_time"],
			"note": "Track position was not synchronized; seek was unreliable in testing.",
		}
	finally:
		if lockAcquired:
			lock.release()


## @brief						Start a prepared named Amazon queue at a 1-based index.
# @param ip						Local IPv4 address of the target player.
# @param queueName				Name returned by BrowseQueue for the copied queue.
# @param queueIndex				1-based position to start in the named queue.
# @return						None after the WiiM accepts the queue start command.
@pyscript_executor
def startTransferQueueAmazon(ip: str, queueName: str, queueIndex: int):
	"""Start the copied list by name; the HA play_queue action only targets CurrentQueue."""
	import html
	import urllib.error
	import urllib.request
	import xml.etree.ElementTree as elementTree

	queueService = "urn:schemas-wiimu-com:service:PlayQueue:1"
	body = (
		'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
		"<s:Body><u:PlayQueueWithIndex "
		f'xmlns:u="{queueService}">'
		f'<QueueName>{html.escape(queueName)}</QueueName>'
		f'<Index>{int(queueIndex)}</Index>'
		"</u:PlayQueueWithIndex></s:Body></s:Envelope>"
	).encode("utf-8")
	request = urllib.request.Request(
		f"http://{ip}:49152/upnp/control/PlayQueue1",
		data=body,
		headers={
			"Content-Type": 'text/xml; charset="utf-8"',
			"SOAPACTION": f'"{queueService}#PlayQueueWithIndex"',
		},
		method="POST",
	)
	try:
		with urllib.request.urlopen(request, timeout=15) as response:
			root = elementTree.fromstring(response.read())
	except urllib.error.HTTPError as exc:
		fault = exc.read().decode("utf-8", errors="replace")
		raise RuntimeError(
			f"Could not start WiiM queue {queueName} at index {queueIndex}: {fault}"
		) from exc
	fault = root.find(".//{http://schemas.xmlsoap.org/soap/envelope/}Fault")
	if fault is not None:
		faultText = elementTree.tostring(fault, encoding="unicode")
		raise RuntimeError(
			f"Could not start WiiM queue {queueName} at index {queueIndex}: {faultText}"
		)


## @brief						Confirm Amazon transfer playback before acting on its source.
# @param sourceIp				Local IPv4 address of the source player.
# @param targetIp				Local IPv4 address of the target player.
# @param prepared				Prepared Amazon queue and source track snapshot.
# @param sourceAction			Source action to apply after playback confirmation.
# @param transferProgress		Optional shared flags for commands sent to either player.
# @return						Confirmed transfer details.
@pyscript_executor
def confirmTransferQueueAmazon(
	sourceIp: str, targetIp: str, prepared: dict, sourceAction: str,
	transferProgress: dict = None,
) -> dict:
	"""Wait through transient metadata gaps and confirm the exact target track."""
	import html
	import json
	import ssl
	import time
	import urllib.error
	import urllib.request
	import xml.etree.ElementTree as elementTree

	queueService = "urn:schemas-wiimu-com:service:PlayQueue:1"
	transportService = "urn:schemas-upnp-org:service:AVTransport:1"

	def soap(ip, service, action, arguments):
		path = "PlayQueue1" if service == queueService else "rendertransport1"
		args = "".join(f"<{key}>{html.escape(str(value))}</{key}>" for key, value in arguments.items())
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
			with urllib.request.urlopen(request, timeout=15) as response:
				root = elementTree.fromstring(response.read())
		except urllib.error.HTTPError as exc:
			payload = exc.read().decode("utf-8", errors="replace")
			raise RuntimeError(f"UPnP {ip} {action} failed: {payload}") from exc
		fault = root.find(".//{http://schemas.xmlsoap.org/soap/envelope/}Fault")
		if fault is not None:
			raise RuntimeError(f"UPnP {ip} {action} returned a SOAP fault.")
		return root

	def requiredText(root, name):
		node = root.find(f".//{{*}}{name}")
		if node is None or node.text is None or not node.text.strip():
			raise RuntimeError(f"UPnP response does not contain {name}.")
		return node.text.strip()

	def httpApi(ip, command):
		if transferProgress is not None:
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

	def position(ip):
		response = soap(ip, transportService, "GetPositionInfo", {"InstanceID": 0})
		metadataText = response.findtext(".//{*}TrackMetaData")
		metadata = None
		if metadataText:
			try:
				metadata = elementTree.fromstring(metadataText)
			except elementTree.ParseError:
				metadata = None
		return {
			"index": int(requiredText(response, "Track")),
			"track_id": metadata.findtext(".//{*}id") if metadata is not None else None,
			"title": metadata.findtext(".//{*}title") if metadata is not None else None,
			"relative_time": requiredText(response, "RelTime"),
		}

	def queueSignature(ip):
		response = soap(ip, queueService, "BrowseQueue", {"QueueName": "CurrentQueue"})
		root = elementTree.fromstring(requiredText(response, "QueueContext"))
		searchUrl = root.findtext("./ListInfo/SearchUrl")
		tracksNode = root.find("Tracks")
		tracks = []
		if tracksNode is not None:
			for node in tracksNode:
				tracks.append((node.findtext("Id"), node.findtext("URL")))
		return searchUrl, tracks

	def playing(ip):
		response = soap(ip, transportService, "GetTransportInfo", {"InstanceID": 0})
		return requiredText(response, "CurrentTransportState") == "PLAYING"

	def elapsedSeconds(value):
		try:
			return sum(int(part) * factor for part, factor in zip(value.split(":"), (3600, 60, 1)))
		except (TypeError, ValueError):
			return 0

	targetIndex = int(prepared["queue_index"])
	firstElapsed = None
	confirmedPosition = None
	for _ in range(20):
		try:
			confirmedPosition = position(targetIp)
			indexResponse = soap(targetIp, queueService, "GetQueueIndex", {"QueueName": "CurrentQueue"})
			targetQueueIndex = int(requiredText(indexResponse, "CurrentIndex"))
			targetStatus = json.loads(httpApi(targetIp, "getPlayerStatusEx"))
			if (
				confirmedPosition["index"] == targetIndex
				and targetQueueIndex == targetIndex
				and confirmedPosition["track_id"] == prepared["track_id"]
				and playing(targetIp)
				and targetStatus.get("vendor") == "Prime"
			):
				elapsed = elapsedSeconds(confirmedPosition["relative_time"])
				if firstElapsed is None:
					firstElapsed = elapsed
				elif elapsed > firstElapsed:
					break
			time.sleep(0.5)
		except (RuntimeError, KeyError, TypeError, ValueError):
			time.sleep(0.5)
	else:
		actualIndex = confirmedPosition.get("index") if confirmedPosition else None
		raise RuntimeError(
			f"Target playback was not confirmed at queue position {targetIndex}; "
			f"the last transport index was {actualIndex}. The source remains active."
		)

	latestSearchUrl, latestTracks = queueSignature(sourceIp)
	sourceNow = position(sourceIp)
	targetNow = position(targetIp)
	targetStatus = json.loads(httpApi(targetIp, "getPlayerStatusEx"))
	if (
		latestSearchUrl != prepared["search_url"]
		or latestTracks != prepared["tracks"]
		or targetNow["index"] != targetIndex
		or targetNow["track_id"] != prepared["track_id"]
		or targetStatus.get("status") != "play"
		or targetStatus.get("vendor") != "Prime"
	):
		raise RuntimeError("The source queue changed or target playback no longer matches the prepared track.")

	if sourceAction != "keep":
		result = httpApi(sourceIp, f"setPlayerCmd:{sourceAction}").strip()
		if result.lower() != "ok":
			raise RuntimeError(f"Source action {sourceAction} was not confirmed: {result}")
		# The device reports a transitional status (for example load) right after the command.
		sourceStatus = None
		for _ in range(10):
			sourceStatus = json.loads(httpApi(sourceIp, "getPlayerStatusEx")).get("status")
			if sourceStatus == sourceAction:
				break
			time.sleep(0.5)
		if sourceStatus != sourceAction:
			raise RuntimeError(f"Source action {sourceAction} was accepted but not confirmed.")

	return {
		"source_stopped": sourceAction == "stop",
		"sourceAction": sourceAction,
		"targetAction": "play",
		"playlist": prepared["playlist"],
		"track_count": prepared["track_count"],
		"queue_index": targetIndex,
		"track_id": prepared["track_id"],
		"title": prepared["title"],
		"source_position_before_action": sourceNow["relative_time"],
		"target_position": targetNow["relative_time"],
		"note": "Track position was not synchronized; seek was unreliable in testing.",
	}


## @brief						Transfer a queue between Home Assistant WiiM entities.
# @param _operation_lock_held 	True when called as part of an operation that owns operationLock.
# @param source					Entity ID of the playing source.
# @param target					Entity ID of the target device.
# @param sourceAction			Action after target playback: stop, pause, keep or play.
# @param targetAction			Target action; currently only play is supported.
# @param restoreTargetOnFailure	Attempt to restore the previous target state after a failure.
# @return						Transfer details as the optional service response.
@service(supports_response="optional")
def wiim_transfer_amazon(
	source: str,
	target: str,
	sourceAction: str = "stop",
	targetAction: str = "play",
	_operation_lock_held: bool = False,
	restoreTargetOnFailure: bool = False,
):
	"""yaml
	{
		"name": "Transfer WiiM queue",
		"description": "Copies the Amazon Music queue and starts the same queue track on the target by its copied queue name. The source action is applied after target playback is confirmed. A target slave leaves its group; a group master keeps its group. The elapsed position within the track is not synchronized.",
		"fields": {
			"source": {
				"name": "Source",
				"description": "Native WiiM media_player entity of the playing source.",
				"required": true,
				"example": "media_player.wiim_schlafzimmer",
				"selector": {"entity": {"filter": [{"domain": "media_player", "integration": "wiim"}]}}
			},
			"target": {
				"name": "Target",
				"description": "Native WiiM media_player entity of the target device.",
				"required": true,
				"example": "media_player.wiim_kueche",
				"selector": {"entity": {"filter": [{"domain": "media_player", "integration": "wiim"}]}}
			},
			"sourceAction": {
				"name": "Source action",
				"description": "Action on the source after target playback is confirmed.",
				"default": "stop",
				"selector": {"select": {"options": ["stop", "pause", "keep", "play"]}}
			},
			"targetAction": {
				"name": "Target action",
				"description": "Start playback on the target.",
				"default": "play",
				"selector": {"select": {"options": ["play"]}}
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
		raise RuntimeError("A WiiM queue transfer is already in progress.")
	elif not _operation_lock_held:
		lockAcquired = True
	try:
		progress = {}
		if restoreTargetOnFailure:
			from wiim_playback import captureTransferTarget, recoverTransferFailure

			saved = captureTransferTarget(source, target, registry)
		progressOption = {"transferProgress": progress} if restoreTargetOnFailure else {}
		try:
			prepared = transferQueueAmazon(
				sourceIp,
				targetIp,
				transferLock,
				"keep",
				targetAction,
				lockAlreadyHeld=True,
				deferPlayback=True,
				**progressOption,
			)
			lastError = None
			for attempt in range(3):
				startTransferQueueAmazon(
					targetIp,
					prepared["playlist"],
					prepared["queue_index"],
				)
				try:
					result = confirmTransferQueueAmazon(
						sourceIp, targetIp, prepared, sourceAction, **progressOption
					)
					break
				except RuntimeError as exc:
					lastError = exc
					if "Target playback was not confirmed" not in str(exc) or attempt == 2:
						raise
			else:
				raise RuntimeError(f"WiiM queue transfer failed after retries: {lastError}")
		except Exception as exc:
			if restoreTargetOnFailure:
				recoverTransferFailure(exc, progress, saved)
			raise
	finally:
		if lockAcquired:
			transferLock.release()
	log.info("WiiM queue transfer completed: %s", result)
	return result
