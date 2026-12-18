# -*- coding: utf-8 -*-
# Copyright © 2024-present Wacom. All rights reserved.
import gzip
import json
import os
import urllib
from http import HTTPStatus
from pathlib import Path
from typing import Any, Optional, List, Dict, Tuple, cast
from urllib.parse import urlparse

import aiohttp

from knowledge import logger
from knowledge.base.entity import (
    DESCRIPTIONS_TAG,
    Description,
    DATA_PROPERTIES_TAG,
    TYPE_TAG,
    URI_TAG,
    LABELS_TAG,
    IS_MAIN_TAG,
    RELATIONS_TAG,
    LOCALE_TAG,
    EntityStatus,
    Label,
    URIS_TAG,
    FORCE_TAG,
    VISIBILITY_TAG,
    RELATION_TAG,
    TEXT_TAG,
    INCLUDE_RELATIONS_TAG,
)
from knowledge.base.language import LocaleCode, EN_US
from knowledge.base.ontology import (
    DataProperty,
    OntologyPropertyReference,
    ThingObject,
    OntologyClassReference,
    ObjectProperty,
    OntologyUpdateStatus,
)
from knowledge.base.response import JobStatus, ErrorLogResponse, NewEntityUrisResponse
from knowledge.nel.base import (
    KnowledgeGraphEntity,
    EntityType,
    KnowledgeSource,
    EntitySource,
)

__all__ = ["AsyncWacomKnowledgeService"]
from knowledge.services import IS_BULK_PARAM, IS_OWNER_PARAM, IndexType
from knowledge.services import (
    SUBJECT_URI,
    RELATION_URI,
    OBJECT_URI,
    LIMIT,
    LISTING,
    TOTAL_COUNT,
    SEARCH_TERM,
    TYPES_PARAMETER,
    SUBJECT,
    OBJECT,
    PREDICATE,
    LIMIT_PARAMETER,
    ESTIMATE_COUNT,
    TARGET,
    ACTIVATION_TAG,
    SEARCH_PATTERN_PARAMETER,
    LITERAL_PARAMETER,
    VALUE,
    NEXT_PAGE_ID_TAG,
    ENTITIES_TAG,
    RESULT_TAG,
    EXACT_MATCH,
)
from knowledge.services.asyncio.base import (
    AsyncServiceAPIClient,
    handle_error,
    ResponseData,
    AsyncSession,
)
from knowledge.services.base import (
    WacomServiceException,
    format_exception,
)
from knowledge.services import DEFAULT_TIMEOUT
from knowledge.services.graph import ENTITY_URI_BATCH_SIZE, Visibility, SearchPattern, MIME_TYPE
from knowledge.services.helper import descriptions_payload, split_updates, entity_payload


# -------------------------------------------- Service API Client ------------------------------------------------------
class AsyncWacomKnowledgeService(AsyncServiceAPIClient):
    """
    AsyncWacomKnowledgeService
    ---------------------
    Async client for the Semantic Ink Private knowledge system.

    Operations for entities:
        - Creation of entities
        - Update of entities
        - Deletion of entities
        - Listing of entities

    Parameters
    ----------
    application_name: str
        Name of the application
    service_url: str
        URL of the service
    service_endpoint: str
        Base endpoint

    Examples
    --------
    >>> import asyncio
    >>> from knowledge.services.asyncio.graph import AsyncWacomKnowledgeService
    >>> from knowledge.base.ontology import OntologyClassReference, ThingObject
    >>>
    >>> async def main():
    ...     client = AsyncWacomKnowledgeService(
    ...         service_url="https://private-knowledge.wacom.com",
    ...         application_name="My App"
    ...     )
    ...     await client.login(tenant_api_key="<tenant_key>", external_user_id="<user_id>")
    ...
    ...     # Create an entity
    ...     entity = ThingObject(concept_type=OntologyClassReference.parse("wacom:core#Person"))
    ...     uri = await client.create_entity(entity)
    ...
    ...     # Retrieve an entity
    ...     retrieved = await client.entity(uri)
    >>>
    >>> asyncio.run(main())
    """

    USER_ENDPOINT: str = "user"
    ENTITY_ENDPOINT: str = "entity"
    ENTITY_BULK_ENDPOINT: str = "entity/bulk"
    ENTITY_IMAGE_ENDPOINT: str = "entity/image/"
    ACTIVATIONS_ENDPOINT: str = "entity/activations"
    LISTING_ENDPOINT: str = "entity/types"
    NAMED_ENTITY_LINKING_ENDPOINT: str = "nel/text"
    RELATION_ENDPOINT: str = "entity/{}/relation"
    RELATIONS_ENDPOINT: str = "entity/{}/relations"
    SEARCH_LABELS_ENDPOINT: str = "semantic-search/labels"
    SEARCH_TYPES_ENDPOINT: str = "semantic-search/types"
    SEARCH_LITERALS_ENDPOINT: str = "semantic-search/literal"
    SEARCH_DESCRIPTION_ENDPOINT: str = "semantic-search/description"
    SEARCH_RELATION_ENDPOINT: str = "semantic-search/relation"
    ONTOLOGY_UPDATE_ENDPOINT: str = "ontology-update"
    IMPORT_ENTITIES_ENDPOINT: str = "import"
    IMPORT_ERROR_LOG_ENDPOINT: str = "import/errorlog"
    MAX_NUMBER_URIS: int = ENTITY_URI_BATCH_SIZE

    def __init__(
        self,
        service_url: str,
        application_name: str,
        base_auth_url: Optional[str] = None,
        service_endpoint: str = "graph/v1",
        verify_calls: bool = True,
        timeout: int = DEFAULT_TIMEOUT,
    ):
        super().__init__(
            service_url=service_url,
            application_name=application_name,
            base_auth_url=base_auth_url,
            service_endpoint=service_endpoint,
            verify_calls=verify_calls,
            timeout=timeout,
        )

    async def entity(self, uri: str, auth_key: Optional[str] = None) -> ThingObject:
        """
        Retrieve entity information from personal knowledge, using the URI as identifier.

        **Remark: ** Object properties (relations) must be requested separately.

        Parameters
        ----------
        uri: str
            URI of entity
        auth_key: Optional[str]
            Use a different auth key than the one from the client

        Returns
        -------
        thing: ThingObject
            Entities with is type URI, description, an image/icon, and tags (labels).

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code or the entity is not found in the knowledge graph
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/{uri}"
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(url, verify_ssl=self.verify_calls, overwrite_auth_token=auth_key)
        if response.ok:
            e: Dict[str, Any] = cast(Dict[str, Any], response.content)
            pref_label: List[Label] = []
            aliases: List[Label] = []
            # Extract labels and alias
            for label in e[LABELS_TAG]:
                if label[IS_MAIN_TAG]:  # Labels
                    pref_label.append(Label.create_from_dict(label))
                else:  # Alias
                    aliases.append(Label.create_from_dict(label))
        else:
            raise await handle_error(f"Retrieving of entity content failed. URI:={uri}.", response)
        # Create ThingObject
        thing: ThingObject = ThingObject.from_dict(e)
        return thing

    async def entities(
        self,
        uris: List[str],
        locale: Optional[LocaleCode] = None,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
        batch_size: int = ENTITY_URI_BATCH_SIZE,
    ) -> List[ThingObject]:
        """
        Retrieve entities information from personal knowledge, using the URI as identifier.

        **Remark: ** Object properties (relations) must be requested separately.

        Parameters
        ----------
        uris: List[str]
            List entity URIs.
        locale: LocaleCode
            ISO-3166 Country Codes and ISO-639 Language Codes in the format <language_code>_<country>, e.g., en_US.
        auth_key: Optional[str]
            Use a different auth key than the one from the client
        timeout: int
            Timeout in seconds. Default: 60 seconds.
        batch_size: int
            Number of URIs per request. The URIs are sent as query parameters, so a long
            list is split across several requests to stay inside the URL length limit.

        Returns
        -------
        things: List[ThingObject]
            Entities with is type URI, description, an image/icon, and tags (labels).
            In the order of the requested URIs, as far as the service returns them.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code or the entity is not found in the knowledge graph
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/"
        things: List[ThingObject] = []
        session: AsyncSession = await self.asyncio_session()
        for chunk in range(0, len(uris), batch_size):
            subset = uris[chunk : chunk + batch_size]
            params: Dict[str, Any] = {URIS_TAG: subset}
            if locale:
                params[LOCALE_TAG] = locale
            response: ResponseData = await session.get(
                url,
                params=params,
                timeout=timeout,
                verify_ssl=self.verify_calls,
                overwrite_auth_token=auth_key,
            )
            if response.ok:
                entities: List[Dict[str, Any]] = cast(List[Dict[str, Any]], response.content)
                for e in entities:
                    thing: ThingObject = ThingObject.from_dict(e)
                    things.append(thing)
            else:
                raise await handle_error(
                    f"Retrieving of entities content failed. List of URIs: {uris}.",
                    response,
                )
        # Create ThingObject
        return things

    async def set_entity_image_local(self, entity_uri: str, path: Path, auth_key: Optional[str] = None) -> str:
        """Setting the image of the entity.
        The image is stored locally.

        Parameters
        ----------
        entity_uri: str
           URI of the entity.
        path: Path
           The path of image.
        auth_key: Optional[str] [default:=None]
           Auth key from user if not set, the client auth key will be used

        Returns
        -------
        image_id: str
           ID of uploaded image

        Raises
        ------
        WacomServiceException
           If the graph service returns an error code.
        """
        with path.open("rb") as fp:
            image_bytes: bytes = fp.read()
            file_name: str = str(path.absolute())
            _, file_extension = os.path.splitext(file_name.lower())
            mime_type = MIME_TYPE[file_extension]
            return await self.set_entity_image(entity_uri, image_bytes, file_name, mime_type, auth_key=auth_key)

    async def set_entity_image_url(
        self,
        entity_uri: str,
        image_url: str,
        file_name: Optional[str] = None,
        mime_type: Optional[str] = None,
        auth_key: Optional[str] = None,
    ) -> str:
        """Setting the image of the entity.
        The image for the URL is downloaded and then pushed to the backend.

        Parameters
        ----------
        auth_key: str
            The auth key from user
        entity_uri: str
            URI of the entity.
        image_url: str
            URL of the image.
        file_name: str [default:=None]
            Name of the file. If None, the name is extracted from URL.
        mime_type: str [default:=None]
            Mime type.
        auth_key: Optional[str] [default:=None]
            Auth key from user if not set, the client auth key will be used

        Returns
        -------
        image_id: str
            ID of uploaded image

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.
        """
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            image_url, verify_ssl=self.verify_calls, overwrite_auth_token=auth_key
        )
        if response.ok:
            image_bytes: bytes = cast(bytes, response.content)
            resolved_file_name: str = image_url if file_name is None else file_name
            if mime_type is None:
                _, file_extension = os.path.splitext(resolved_file_name.lower())
                if file_extension not in MIME_TYPE:
                    raise WacomServiceException(
                        "Creation of entity image failed. Mime-type cannot be identified or is not supported."
                    )
                mime_type = MIME_TYPE[file_extension]

            return await self.set_entity_image(
                entity_uri,
                image_bytes,
                resolved_file_name,
                mime_type,
                auth_key=auth_key,
            )
        raise await handle_error(f"Creation of entity image failed. URI:={entity_uri}.", response)

    async def set_entity_image(
        self,
        entity_uri: str,
        image_byte: bytes,
        file_name: str = "icon.jpg",
        mime_type: str = "image/jpeg",
        auth_key: Optional[str] = None,
    ) -> str:
        """Setting the image of the entity.
        The image for the URL is downloaded and then pushed to the backend.

        Parameters
        ----------
        entity_uri: str
            URI of the entity.
        image_byte: bytes
            Binary-encoded image.
        file_name: str [default:=None]
            Name of the file. If None, the name is extracted from URL.
        mime_type: str [default:=None]
            Mime type.
        auth_key: Optional[str] [default:=None]
            Auth key from user if not set, the client auth key will be used
        Returns
        -------
        image_id: str
            ID of uploaded image

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.
        """
        data: aiohttp.FormData = aiohttp.FormData()
        data.add_field("file", image_byte, filename=file_name, content_type=mime_type)
        url: str = f"{self.service_base_url}{self.ENTITY_IMAGE_ENDPOINT}{urllib.parse.quote(entity_uri)}"
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.patch(
            url,
            data=data,
            timeout=DEFAULT_TIMEOUT,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
            ignore_content_type=True,
        )
        if response.ok:
            content = cast(Dict[str, Any], response.content)
            image_id: str = str(content["imageId"])
        else:
            raise await handle_error(
                f"Creation of entity image failed. URI:={entity_uri}.",
                response,
            )
        return image_id

    async def delete_entities(self, uris: List[str], force: bool = False, auth_key: Optional[str] = None) -> None:
        """
        Delete a list of entities.

        Parameters
        ----------
        uris: List[str]
            List of entity URIs. **Remark: ** More than 100 entities are not possible in one request
        force: bool
            Force deletion process
        auth_key: Optional[str]
            Use a different auth key than the one from the client

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        ValueError
            If more than 100 entities are given
        """
        if len(uris) > 100:
            raise ValueError("Please delete less than 100 entities.")
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}"
        params: Dict[str, Any] = {URIS_TAG: uris, FORCE_TAG: str(force)}
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.delete(
            url,
            params=params,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error("Deletion of entities failed.", response, parameters=params)

    async def delete_entity(self, uri: str, force: bool = False, auth_key: Optional[str] = None) -> None:
        """
        Deletes an entity.

        Parameters
        ----------
        uri: str
            URI of entity
        force: bool
            Force deletion process
        auth_key: Optional[str]
            Use a different auth key than the one from the client

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/{uri}"
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.delete(
            url,
            params={FORCE_TAG: str(force)},
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error(f"Deletion of entity failed. URI:={uri}.", response)

    async def exists(self, uri: str) -> bool:
        """
        Check if an entity exists in the knowledge graph.

        Parameters
        ----------
        uri: str -
            URI for entity

        Returns
        -------
        flag: bool
            Flag if the entity does exist
        """
        try:
            obj: ThingObject = await self.entity(uri)
            return obj is not None
        except WacomServiceException:
            return False

    @staticmethod
    async def __entity__(entity: ThingObject) -> Dict[str, Any]:
        """
        A static asynchronous method to process a given `ThingObject` entity and return its payload.

        Parameters
        ----------
        entity : ThingObject
            The input object of type `ThingObject` that needs to be processed.

        Returns
        -------
        Any
            The payload resulting from processing the input `ThingObject`.
        """
        return entity_payload(entity)

    async def create_entity_bulk(
        self,
        entities: List[ThingObject],
        batch_size: int = 10,
        ignore_images: bool = False,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> List[ThingObject]:
        """
        Creates entity in the graph.

        Parameters
        ----------
        entities: List[ThingObject]
            Entities
        batch_size: int
            Batch size
        ignore_images: bool
            Do not automatically upload images
        auth_key: Optional[str]
            If the auth key is not set, the client auth key will be used.

        Returns
        -------
        uris: List[ThingObject]
            List of ThingObjects with URI

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_BULK_ENDPOINT}"
        session: AsyncSession = await self.asyncio_session()
        for bulk_idx in range(0, len(entities), batch_size):
            batch: List[ThingObject] = entities[bulk_idx : bulk_idx + batch_size]
            # Serialise per batch rather than up front: a large import would otherwise hold
            # the payload of every entity in memory before the first request goes out.
            payload: List[Dict[str, Any]] = [await AsyncWacomKnowledgeService.__entity__(e) for e in batch]
            response: ResponseData = await session.post(
                url,
                json=payload,
                timeout=timeout,
                verify_ssl=self.verify_calls,
                overwrite_auth_token=auth_key,
            )
            if not response.ok:
                raise await handle_error("Pushing entity failed.", response)
            response_dict: Dict[str, Any] = cast(Dict[str, Any], response.content)
            for idx, uri in enumerate(response_dict[URIS_TAG]):
                # Assign the URI before anything that can fail: the entity already exists
                # server-side, and dropping its URI would leave the caller unable to
                # reference it and prone to creating a duplicate on retry.
                entity: ThingObject = entities[bulk_idx + idx]
                entity.uri = uri
                entity_image: Optional[str] = entity.image
                if entity_image is not None and entity_image != "" and not ignore_images:
                    try:
                        await self.set_entity_image_url(uri, entity_image, auth_key=auth_key)
                    except WacomServiceException as we:
                        if logger:
                            logger.error(f"Failed to upload image for entity {uri}. {format_exception(we)}")
        return entities

    async def create_entity(
        self,
        entity: ThingObject,
        auth_key: Optional[str] = None,
        ignore_image: bool = False,
    ) -> str:
        """
        Creates entity in the graph.

        Parameters
        ----------
        entity: ThingObject
            Entities object that needs to be created
        auth_key: Optional[str]
            Use a different auth key than the one from the client
        ignore_image: bool
            Ignore image.

        Returns
        -------
        uri: str
            URI of entity

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}"
        payload: Dict[str, Any] = await AsyncWacomKnowledgeService.__entity__(entity)
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.post(
            url,
            json=payload,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            content = cast(Dict[str, Any], response.content)
            uri: str = str(content[URI_TAG])
            if not ignore_image:
                # Set image
                if entity.image is not None and entity.image.startswith("file:"):
                    p = urlparse(entity.image)
                    await self.set_entity_image_local(uri, Path(p.path), auth_key=auth_key)
                elif entity.image is not None and entity.image != "":
                    await self.set_entity_image_url(uri, entity.image, auth_key=auth_key)
            return uri
        # Handle error
        raise await handle_error("Creation of entity failed.", response, payload=payload)

    async def import_entities(
        self,
        entities: List[ThingObject],
        is_bulk: bool = False,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> str:
        """Import entities to the graph.

        Parameters
        ----------
        entities: List[ThingObject]
            List of entities to import.
        is_bulk: bool (Default:= False)
            If True, the request sets ``isBulk=true`` and the service handles the file with its bulk import
            pipeline instead of the default one.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        job_id: str
            ID of the job

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.
        """
        ndjson_lines: List[str] = []
        for obj in entities:
            data_dict = obj.__import_format_dict__()
            ndjson_lines.append(json.dumps(data_dict))  # Convert each dict to a JSON string

        ndjson_content = "\n".join(ndjson_lines)  # Join JSON strings with a newline
        # Compress the NDJSON string to a gzip byte array
        compressed_data: bytes = gzip.compress(ndjson_content.encode("utf-8"))
        url: str = f"{self.service_base_url}{self.IMPORT_ENTITIES_ENDPOINT}"
        data: aiohttp.FormData = aiohttp.FormData()
        data.add_field(
            "file",
            compressed_data,
            filename="import.njson.gz",
            content_type="application/x-gzip",
        )
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.post(
            url,
            data=data,
            params={IS_BULK_PARAM: str(is_bulk).lower()},
            timeout=timeout,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
            ignore_content_type=True,
        )
        if response.ok:
            structure: Dict[str, Any] = cast(Dict[str, Any], response.content)
            return str(structure["jobId"])
        raise await handle_error("Import endpoint returns an error.", response)

    async def import_entities_from_file(
        self,
        file_path: Path,
        is_bulk: bool = False,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> str:
        """Import entities from a file to the graph.

        Parameters
        ----------
        file_path: Path
            Path to the file containing entities in NDJSON format.
        is_bulk: bool (Default:= False)
            If True, the request sets ``isBulk=true`` and the service handles the file with its bulk import
            pipeline instead of the default one.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        job_id: str
            ID of the job

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.
        FileNotFoundError
            If the file path does not exist.
        """
        if not file_path.exists():
            raise FileNotFoundError(f"The file {file_path} does not exist.")
        with file_path.open("rb") as file:
            # Compress the NDJSON string to a gzip byte array
            compressed_data: bytes = file.read()
            data: aiohttp.FormData = aiohttp.FormData()
            data.add_field(
                "file",
                compressed_data,
                filename="import.njson.gz",
                content_type="application/x-gzip",
            )
            url: str = f"{self.service_base_url}{self.IMPORT_ENTITIES_ENDPOINT}"
            session: AsyncSession = await self.asyncio_session()
            response: ResponseData = await session.post(
                url,
                data=data,
                params={IS_BULK_PARAM: str(is_bulk).lower()},
                timeout=timeout,
                verify_ssl=self.verify_calls,
                overwrite_auth_token=auth_key,
                ignore_content_type=True,
            )
            if response.ok:
                structure: Dict[str, Any] = cast(Dict[str, Any], response.content)
                return str(structure["jobId"])
            raise await handle_error("Import endpoint returns an error.", response)

    async def job_status(
        self,
        job_id: str,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> JobStatus:
        """
        Retrieve the status of the job.

        Parameters
        ----------
        job_id: str
            ID of the job
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        job_status: JobStatus
            Status of the job
        """
        if auth_key is None:
            auth_key, _ = await self.handle_token()
        url: str = f"{self.service_base_url}{self.IMPORT_ENTITIES_ENDPOINT}/{job_id}"
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            timeout=timeout,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            structure: Dict[str, Any] = cast(Dict[str, Any], response.content)
            return JobStatus.from_dict(structure)
        raise await handle_error(f"Retrieving job status for {job_id} failed.", response)

    async def import_error_log(
        self,
        job_id: str,
        auth_key: Optional[str] = None,
        next_page_id: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> ErrorLogResponse:
        """
        Retrieve the error log of the job.

        Parameters
        ----------
        job_id: str
            ID of the job
        next_page_id: Optional[str] = None
            ID of the next page within pagination.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        error: ErrorLogResponse
            Error log of the job
        """
        url: str = f"{self.service_base_url}{self.IMPORT_ERROR_LOG_ENDPOINT}/{job_id}"
        params: Dict[str, str] = {NEXT_PAGE_ID_TAG: next_page_id} if next_page_id else {}
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            params=params,
            timeout=timeout,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            structure: Dict[str, Any] = cast(Dict[str, Any], response.content)
            return ErrorLogResponse.from_dict(structure)
        raise await handle_error(f"Retrieving job status for {job_id} failed.", response)

    async def import_new_uris(
        self,
        job_id: str,
        auth_key: Optional[str] = None,
        next_page_id: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> NewEntityUrisResponse:
        """
        Retrieve the new entity uris from the job.

        Parameters
        ----------
        job_id: str
            ID of the job
        next_page_id: Optional[str] = None
            ID of the next page within pagination.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        response: NewEntityUrisResponse
            New entity uris of the job.
        """
        url: str = f"{self.service_base_url}{self.IMPORT_ENTITIES_ENDPOINT}/{job_id}/new-entities"
        params: Dict[str, str] = {NEXT_PAGE_ID_TAG: next_page_id} if next_page_id else {}
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            params=params,
            timeout=timeout,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            structure: Dict[str, Any] = cast(Dict[str, Any], response.content)
            return NewEntityUrisResponse.from_dict(structure)
        raise await handle_error(f"Retrieving job status for {job_id} failed.", response)

    async def update_entity(
        self,
        entity: ThingObject,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        """
        Updates entity in the graph.

        Parameters
        ----------
        entity: ThingObject
            entity object
        auth_key: Optional[str]
            Use a different auth key than the one from the client
        timeout: int
            Timeout in seconds. Default: 60 seconds.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        auth_key_resolved: Optional[str] = auth_key
        if auth_key_resolved is None:
            auth_key_resolved, _ = await self.handle_token()
        uri: str = entity.uri if entity.uri is not None else ""
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/{uri}"
        # Header info

        payload: Dict[str, Any] = await AsyncWacomKnowledgeService.__entity__(entity)
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.patch(
            url,
            json=payload,
            timeout=timeout,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key_resolved,
        )
        if not response.ok:
            raise await handle_error(
                f"Update of entity failed. URI:={uri}.",
                response,
                payload=payload,
            )

    async def add_entity_indexes(
        self,
        entity_uri: str,
        targets: List[IndexType],
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> Dict[str, Any]:
        """
        Updates index targets of an entity. The index targets can be set to "NEL", "ElasticSearch", "VectorSearchWord",
        or "VectorSearchDocument".
        If the target is already set for the entity, there will be no changes.

        Parameters
        ----------
        entity_uri: str
            URI of entity
        targets: List[IndexType]
            List of indexing targets
        auth_key: Optional[str]
            If the auth key is set, the logged-in user (if any) will be ignored and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        update_status: Dict[str, Any]
            Status per target (depending on the targets of the entity and the ones set in the request). If the entity
            already has the target set, the status will be "Target already exists" for that target;
            otherwise it will be "UPSERT".

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        if auth_key is None:
            auth_key, _ = await self.handle_token()
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/{entity_uri}/indexes"
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.patch(
            url,
            json=targets,
            timeout=timeout,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error(
                f"Update of entity indexes failed. URI:={entity_uri}.",
                response,
                payload={"targets": targets},
            )
        response_dict: Dict[str, Any] = cast(Dict[str, Any], response.content)
        return response_dict

    async def remove_entity_indexes(
        self,
        entity_uri: str,
        targets: List[IndexType],
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> Dict[str, Any]:
        """
        Deletes the search index for a given entity.

        Parameters
        ----------
        entity_uri: str
            URI of entity
        targets: List[IndexType]
            List of indexing targets
        auth_key: Optional[str]
            If the auth key is set, the logged-in user (if any) will be ignored and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        update_status: Dict[str, Any]
            Status per target (depending on the targets of entity and the ones set in the request), e.g.,
            response will only contain {"NEL": "DELETE"}, if NEL is the only target in the request.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        if auth_key is None:
            auth_key, _ = await self.handle_token()
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/{entity_uri}/indexes"
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.delete(
            url,
            json=targets,
            timeout=timeout,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error(
                f"Deletion of entity indexes failed. URI:={entity_uri}.",
                response,
                payload={"targets": targets},
            )
        response_dict: Dict[str, Any] = cast(Dict[str, Any], response.content)
        return response_dict

    async def relations(
        self, uri: str, auth_key: Optional[str] = None, timeout: int = DEFAULT_TIMEOUT
    ) -> Dict[OntologyPropertyReference, ObjectProperty]:
        """
        Retrieve the relations (object properties) of an entity.

        Parameters
        ----------
        uri: str
            Entities URI of the source

        auth_key: Optional[str]
            Use a different auth key than the one from the client

        timeout: int
            Request timeout in seconds (default: 60 seconds)

        Returns
        -------
        relations: Dict[OntologyPropertyReference, ObjectProperty]
            All relations a dict

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = (
            f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/{urllib.parse.quote(uri)}"
            f"/relations"
        )
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            verify_ssl=self.verify_calls,
            timeout=timeout,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            content = cast(Dict[str, Any], response.content)
            rel: List[Any] = content.get(RELATIONS_TAG, [])
            return ObjectProperty.create_from_list(rel)

        raise await handle_error(f"Retrieving of relations failed. URI:={uri}.", response)

    async def labels(self, uri: str, locale: LocaleCode = EN_US, auth_key: Optional[str] = None) -> List[Label]:
        """
        Extract list labels of entity.

        Parameters
        ----------
        uri: str
            Entities URI of the source
        locale: str
            ISO-3166 Country Codes and ISO-639 Language Codes in the format <language_code>_<country>, e.g., en_US.
        auth_key: Optional[str] = None
            Use a different auth key than the one from the client

        Returns
        -------
        labels: List[Label]
            List of labels of an entity.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        if auth_key is None:
            auth_key, _ = await self.handle_token()
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/{uri}/labels"
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            params={
                LOCALE_TAG: locale,
            },
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            content = cast(Dict[str, Any], response.content)
            labels: List[Any] = content.get(LABELS_TAG, [])
            return [Label.create_from_dict(label) for label in labels]
        raise await handle_error(f"Failed to pull labels. URI:={uri}.", response)

    async def descriptions(
        self,
        uri: str,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> List[Description]:
        """
        Retrieve the localized descriptions of an entity.

        **Remark:**
        This reads the descriptions independently of the entity itself, so it does not pull
        labels, literals or relations along with them. `entity` returns the descriptions of
        the requested locale as part of the entity.

        Parameters
        ----------
        uri: str
            URI of the entity.
        auth_key: Optional[str] [default:= None]
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        descriptions: List[Description]
            Descriptions of the entity, one per locale. Empty if it has none.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code. A 404 means the entity does not exist.
        """
        url: str = (
            f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/"
            f"{urllib.parse.quote(uri)}/descriptions"
        )
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            timeout=timeout,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error("Retrieving the descriptions failed.", response)
        return AsyncWacomKnowledgeService.__descriptions__(response)

    async def update_descriptions(
        self,
        uri: str,
        descriptions: Optional[List[Description]],
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> List[Description]:
        """
        Update the localized descriptions of an entity.

        `descriptions` carries three distinct meanings:

        ===================  ==================================================================
        `descriptions`       Effect
        ===================  ==================================================================
        `None`               No-op. The key is omitted, existing descriptions are untouched
                             and the service answers 204 with no body.
        Non-empty list       **Replace.** The entity ends up with exactly these descriptions;
                             any locale not present in the list is deleted.
        `[]` (empty list)    Delete all. Every description of the entity is removed.
        ===================  ==================================================================

        **The non-empty case replaces the whole set — it does not merge.** Verified against
        the service: an entity holding `en_US` and `de_DE`, patched with only `en_US`, is
        left with `en_US` alone. Always pass the complete set the entity should end up with;
        to change one locale, read the current descriptions first and send them back
        together with the change.

        `None` and `[]` are also **not** interchangeable — passing an empty list where
        `None` was meant deletes the entity's descriptions.

        Parameters
        ----------
        uri: str
            URI of the entity.
        descriptions: Optional[List[Description]]
            The complete set of descriptions the entity should end up with, an empty list to
            delete all of them, or None for a no-op. Entries without content are dropped.
        auth_key: Optional[str] [default:= None]
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        descriptions: List[Description]
            Descriptions the entity carries after the update. Empty for a no-op, which
            returns 204 and therefore no body.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code. A 404 means the entity does not exist.
        """
        url: str = (
            f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/"
            f"{urllib.parse.quote(uri)}/descriptions"
        )
        payload: Dict[str, Any] = {} if descriptions is None else {DESCRIPTIONS_TAG: descriptions_payload(descriptions)}
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.patch(
            url,
            json=payload,
            timeout=timeout,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error("Updating the descriptions failed.", response)
        return AsyncWacomKnowledgeService.__descriptions__(response)

    @staticmethod
    def __descriptions__(response: ResponseData) -> List[Description]:
        """
        Parse a `DescriptionsResponseModel` body.

        Parameters
        ----------
        response: ResponseData
            Response of a descriptions request. A 204 carries no body.

        Returns
        -------
        descriptions: List[Description]
            Parsed descriptions, empty when the response carries none.
        """
        if response.status == HTTPStatus.NO_CONTENT or not isinstance(response.content, dict):
            return []
        return [Description.create_from_dict(desc) for desc in response.content.get(DESCRIPTIONS_TAG) or []]

    async def literals(
        self, uri: str, locale: LocaleCode = EN_US, auth_key: Optional[str] = None
    ) -> List[DataProperty]:
        """
        Collect all literals of entity.

        Parameters
        ----------
        uri: str
            Entities URI of the source
        locale: LocaleCode [default:=EN_US]
            ISO-3166 Country Codes and ISO-639 Language Codes in the format <language_code>_<country>, e.g., en_US.
        auth_key: Optional[str] [default:=None]
            Use a different auth key than the one from the client
        Returns
        -------
        literals: List[DataProperty]
            List of data properties of an entity.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/{uri}/literals"
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            params={
                LOCALE_TAG: locale,
            },
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            content = cast(Dict[str, Any], response.content)
            literals: List[Any] = content.get(DATA_PROPERTIES_TAG, [])
            return DataProperty.create_from_list(literals)
        raise await handle_error(f"Failed to pull literals. URI:={uri}.", response)

    async def create_relation(
        self,
        source: str,
        relation: OntologyPropertyReference,
        target: str,
        auth_key: Optional[str] = None,
    ) -> None:
        """
        Creates a relation for an entity to a source entity.

        **Remark:**
        If the ontology declares an `inverseOf` partner for the relation, the service
        materializes the reciprocal edge as well. One call therefore yields all four views
        of the edge - the relation outgoing on the source and incoming on the target, and
        its inverse outgoing on the target and incoming on the source. Creating the
        reciprocal explicitly is rejected with `409 The relation already exists`.

        Parameters
        ----------
        source: str
            Entities URI of the source
        relation: OntologyPropertyReference
            ObjectProperty property
        target: str
            Entities URI of the target
        auth_key: Optional[str] [default:=None]
            Use a different auth key than the one from the client

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code. A 409 means the relation already
            exists - including when it was created implicitly as the inverse of another.
            A 4xx also follows when the source or the target violates the property's
            declared domain or range.
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/{source}/relation"
        params: Dict[str, str] = {RELATION_TAG: relation.iri, TARGET: target}
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.post(
            url,
            params=params,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error(
                f"Creation of relation failed. URI:={source}.",
                response,
                parameters=params,
            )

    async def create_relations_bulk(
        self,
        source: str,
        relations: Dict[OntologyPropertyReference, List[str]],
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        """
        Creates all the relations for an entity to a source entity.

        Parameters
        ----------
        source: str
            Entities URI of the source

        relations: Dict[OntologyPropertyReference, List[str]]
            ObjectProperty property and target mapping.

        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.

        timeout: int
            Request timeout in seconds (default: 60 seconds)

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/{source}/relations"
        session: AsyncSession = await self.asyncio_session()
        for update_bulk in split_updates(relations):
            response: ResponseData = await session.post(
                url,
                json=update_bulk,
                verify_ssl=self.verify_calls,
                timeout=timeout,
                overwrite_auth_token=auth_key,
            )
            if not response.ok:
                raise await handle_error(
                    f"Creation of relation failed. URI:={source}.",
                    response,
                )

    async def remove_relation(
        self,
        source: str,
        relation: OntologyPropertyReference,
        target: str,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        """
        Removes a relation.

        Parameters
        ----------
        source: str
            Entities uri of the source
        relation: OntologyPropertyReference
            ObjectProperty property
        target: str
            Entities uri of the target
        auth_key: Optional[str] [default:=None]
            Use a different auth key than the one from the client
        timeout: int
            Request timeout in seconds (default: 60 seconds)

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/{source}/relation"
        params: Dict[str, str] = {RELATION_TAG: relation.iri, TARGET: target}
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.delete(
            url,
            params=params,
            timeout=timeout,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error(
                f"Removal of relation failed. URI:={source}.",
                response,
                parameters=params,
            )

    async def activations(
        self,
        uris: List[str],
        depth: int,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> Tuple[Dict[str, ThingObject], List[Tuple[str, OntologyPropertyReference, str]]]:
        """
        Spreading activation, retrieving the entities related to an entity.

        Parameters
        ----------
        uris: List[str]
            List of URIS for entity.
        depth: int
            Depth of activations
        auth_key: Optional[str] [default:=None]
            Use a different auth key than the one from the client
        timeout: int
            Request timeout in seconds (default: 60 seconds)

        Returns
        -------
        entity_map: Dict[str, ThingObject]
            Map with entity and its URI as a key.
        relations: List[Tuple[str, OntologyPropertyReference, str]]
            List of relations with subject predicate, (Property), and subject

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code, and activation failed.
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ACTIVATIONS_ENDPOINT}"
        params: Dict[str, Any] = {URIS_TAG: uris, ACTIVATION_TAG: depth}

        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            params=params,
            verify_ssl=self.verify_calls,
            timeout=timeout,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            entities: Dict[str, Any] = cast(Dict[str, Any], response.content)
            things: Dict[str, ThingObject] = {e[URI_TAG]: ThingObject.from_dict(e) for e in entities[ENTITIES_TAG]}
            relations: List[Tuple[str, OntologyPropertyReference, str]] = []
            for r in entities[RELATIONS_TAG]:
                relation: OntologyPropertyReference = OntologyPropertyReference.parse(r[PREDICATE])
                relations.append((r[SUBJECT], relation, r[OBJECT]))
                if r[SUBJECT] in things:
                    things[r[SUBJECT]].add_relation(ObjectProperty(relation, outgoing=[r[OBJECT]]))
            return things, relations

        raise await handle_error(f"Activation failed. URIS:={uris}.", response, parameters=params)

    async def activation(
        self,
        uri: str,
        depth: int,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> Tuple[Dict[str, ThingObject], List[Tuple[str, OntologyPropertyReference, str]]]:
        """
        Spreading activation for a single entity, retrieving its related entities up to the given depth.

        Parameters
        ----------
        uri: str
            URI of the entity to activate.
        depth: int
            Depth of activation.
        auth_key: Optional[str] [default:=None]
            Use a different auth key than the one from the client.
        timeout: int
            Request timeout in seconds (default: 60 seconds).

        Returns
        -------
        entity_map: Dict[str, ThingObject]
            Map with entity and its URI as a key.
        relations: List[Tuple[str, OntologyPropertyReference, str]]
            List of relations as (subject URI, predicate property, object URI) tuples.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code, and activation failed.
        """
        url: str = (
            f"{self.service_base_url}{AsyncWacomKnowledgeService.ENTITY_ENDPOINT}/"
            f"{urllib.parse.quote(uri)}/activation"
        )
        params: Dict[str, Any] = {ACTIVATION_TAG: depth}

        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            params=params,
            verify_ssl=self.verify_calls,
            timeout=timeout,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            entities: Dict[str, Any] = cast(Dict[str, Any], response.content)
            things: Dict[str, ThingObject] = {e[URI_TAG]: ThingObject.from_dict(e) for e in entities[ENTITIES_TAG]}
            relations: List[Tuple[str, OntologyPropertyReference, str]] = []
            for r in entities[RELATIONS_TAG]:
                relation: OntologyPropertyReference = OntologyPropertyReference.parse(r[PREDICATE])
                relations.append((r[SUBJECT], relation, r[OBJECT]))
                if r[SUBJECT] in things:
                    things[r[SUBJECT]].add_relation(ObjectProperty(relation, outgoing=[r[OBJECT]]))
            return things, relations

        raise await handle_error(f"Activation failed. URI:={uri}.", response, parameters=params)

    async def listing(
        self,
        filter_type: OntologyClassReference,
        page_id: Optional[str] = None,
        limit: int = 30,
        locale: Optional[LocaleCode] = None,
        visibility: Optional[Visibility] = None,
        is_owner: Optional[bool] = None,
        include_relations: Optional[bool] = None,
        estimate_count: bool = False,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> Tuple[List[ThingObject], int, str]:
        """
        List all entities visible to users.

        Parameters
        ----------
        filter_type: OntologyClassReference
            Filtering with entity
        page_id: Optional[str] = [default:=None]
            Page id. Start from this page id
        limit: int
            Limit of the returned entities.
        locale: Optional[LocaleCode] [default:=None]
            ISO-3166 Country Codes and ISO-639 Language Codes in the format '<language_code>_<country>', e.g., en_US.
        visibility: Optional[Visibility] [default:=None]
            Filter the entities based on its visibilities
        is_owner: Optional[bool] [default:=None]
            Filter the entities based on its owner
        include_relations: Optional[bool] [default:=None]
            Include relations in the response.
        estimate_count: bool = [default:=False]
            Request an estimate of the entities in a tenant.
        auth_key: Optional[str] = [default:= None]
            Auth key from user if not set, the client auth key will be used
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        entities: List[ThingObject]
            List of entities
        estimated_total_number: int
            Number of all entities
        next_page_id: str
            Identifier of the next page

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.LISTING_ENDPOINT}"
        # Parameter with filtering and limit
        parameters: Dict[str, str] = {
            TYPE_TAG: filter_type.iri,
            LIMIT_PARAMETER: str(limit),
            ESTIMATE_COUNT: str(estimate_count),
        }
        if is_owner is not None:
            parameters[IS_OWNER_PARAM] = str(is_owner)
        if locale:
            parameters[LOCALE_TAG] = locale
        if visibility:
            parameters[VISIBILITY_TAG] = str(visibility.value)
        if include_relations:
            parameters[INCLUDE_RELATIONS_TAG] = str(include_relations)
        # If filtering is configured
        if page_id is not None:
            parameters[NEXT_PAGE_ID_TAG] = page_id
        session: AsyncSession = await self.asyncio_session()

        # Send request
        response: ResponseData = await session.get(
            url,
            params=parameters,
            verify_ssl=self.verify_calls,
            timeout=timeout,
            overwrite_auth_token=auth_key,
        )
        # If the response is successful
        if response.ok:
            entities_resp: Dict[str, Any] = cast(Dict[str, Any], response.content)
            next_page_id: str = entities_resp[NEXT_PAGE_ID_TAG]
            estimated_total_number: int = entities_resp.get(TOTAL_COUNT, 0)
            entities: List[ThingObject] = []
            if LISTING in entities_resp:
                for e in entities_resp[LISTING]:
                    thing: ThingObject = ThingObject.from_dict(e)
                    thing.status_flag = EntityStatus.SYNCED
                    entities.append(thing)
            return entities, estimated_total_number, next_page_id
        raise await handle_error(
            f"Failed to list the entities (since:= {page_id}, limit:={limit}). ",
            response,
        )

    async def ontology_update(self, fix: bool = False, auth_key: Optional[str] = None) -> None:
        """
        Apply the committed ontology to the graph.

        **Remark: **
        Works for users with the role 'TenantAdmin'.

        The call only **accepts** the apply; the work continues in the background while the
        tenant is locked, and graph writes (entities, groups, content) are rejected until it
        completes. Poll `ontology_update_status` until it reports `is_idle` before writing.
        A `Failed` status is resumed - not redone - by calling this method with `fix=True`,
        which is permitted even while the tenant is locked.

        Parameters
        ----------
        fix: bool [default:=False]
            Resume a failed or pending ontology update instead of applying a new version.
        auth_key: Optional[str] [default:=None]
            Auth key from user if not set, the client auth key will be used

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code and the apply was not accepted. A 400
            means no committed version exists, or a failed / pending update must be fixed
            first. A 409 means the committed version is already applied, the committed
            version is older than the applied one, an import job is running, or the apply
            failed mid-flight and has to be resumed with `fix=True`.
        """
        url: str = (
            f"{self.service_base_url}{AsyncWacomKnowledgeService.ONTOLOGY_UPDATE_ENDPOINT}" f"{'/fix' if fix else ''}"
        )
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.patch(
            url,
            timeout=DEFAULT_TIMEOUT,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error("Ontology update failed. ", response)

    async def ontology_update_status(self, auth_key: Optional[str] = None) -> OntologyUpdateStatus:
        """
        Retrieve the status of the tenant's ontology update.

        **Remark: **
        Works for users with the role 'TenantAdmin'.

        `ontology_update` returns as soon as the apply is accepted, so this is how a caller
        learns that the background work finished (`is_idle`) or failed (`has_failed`).
        Status reads are never blocked by a locked tenant.

        Parameters
        ----------
        auth_key: Optional[str] [default:=None]
            Auth key from user if not set, the client auth key will be used

        Returns
        -------
        status: OntologyUpdateStatus
            Status of the ontology update. `is_idle` is reported both before the first apply
            and after a completed one.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.ONTOLOGY_UPDATE_ENDPOINT}/status"
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            timeout=DEFAULT_TIMEOUT,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error("Retrieving the ontology update status failed. ", response)
        return OntologyUpdateStatus.from_dict(cast(Dict[str, Any], response.content))

    async def search_all(
        self,
        search_term: str,
        language_code: LocaleCode,
        types: List[OntologyClassReference],
        limit: int = 30,
        next_page_id: Optional[str] = None,
        auth_key: Optional[str] = None,
    ) -> Tuple[List[ThingObject], str]:
        """Search term in labels, literals, and description.

        Parameters
        ----------
        search_term: str
            Search term.
        language_code: LocaleCode
            ISO-3166 Country Codes and ISO-639 Language Codes in the format '<language_code>_<country>', e.g., en_US.
        types: List[OntologyClassReference]
            Limits the types for search.
        limit: int  (default:= 30)
            Size of the page for pagination.
        next_page_id: Optional[str] [default:=None]
            ID of the next page within pagination.
        auth_key: Optional[str] [default:=None]
            Auth key from user if not set, the client auth key will be used

        Returns
        -------
        results: List[ThingObject]
            List of things matching the search term
        next_page_id: str
            ID of the next page.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.
        """
        parameters: Dict[str, Any] = {
            SEARCH_TERM: search_term,
            LOCALE_TAG: language_code,
            TYPES_PARAMETER: [ot.iri for ot in types],
            LIMIT: limit,
        }
        # Only add the next page id if it is not None
        if next_page_id is not None:
            parameters[NEXT_PAGE_ID_TAG] = next_page_id
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.SEARCH_TYPES_ENDPOINT}"
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            params=parameters,
            timeout=DEFAULT_TIMEOUT,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error(
                f"Search on labels {search_term} failed. ",
                response,
                parameters=parameters,
            )
        return await AsyncWacomKnowledgeService.__search_results__(cast(Dict[str, Any], response.content))

    async def search_labels(
        self,
        search_term: str,
        language_code: LocaleCode,
        exact_match: bool = False,
        limit: int = 30,
        next_page_id: Optional[str] = None,
        auth_key: Optional[str] = None,
    ) -> Tuple[List[ThingObject], str]:
        """Search for matches in labels.

        Parameters
        ----------
        search_term: str
            Search term.
        language_code: LocaleCode
            ISO-3166 Country Codes and ISO-639 Language Codes in the format '<language_code>_<country>', e.g., en_US.
        exact_match: bool [default:=False]
            Exact match of the search term.
        limit: int  (default:= 30)
            Size of the page for pagination.
        next_page_id: str [default:=None]
            ID of the next page within pagination.
        auth_key: Optional[str] [default:=None]
            Auth key from user if not set, the client auth key will be used

        Returns
        -------
        results: List[ThingObject]
            List of things matching the search term
        next_page_id: str
            ID of the next page.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.SEARCH_LABELS_ENDPOINT}"
        parameters: Dict[str, Any] = {
            SEARCH_TERM: search_term,
            LOCALE_TAG: language_code,
            EXACT_MATCH: str(exact_match),
            LIMIT: str(limit),
        }
        # Only add the next page id if it is not None
        if next_page_id is not None:
            parameters[NEXT_PAGE_ID_TAG] = next_page_id

        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            params=parameters,
            timeout=DEFAULT_TIMEOUT,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error(
                f"Search on labels {search_term} failed. ",
                response,
                parameters=parameters,
            )
        (
            entities_result,
            next_page_id_result,
        ) = await AsyncWacomKnowledgeService.__search_results__(cast(Dict[str, Any], response.content))
        return entities_result, next_page_id_result

    async def search_literal(
        self,
        search_term: str,
        literal: OntologyPropertyReference,
        pattern: SearchPattern = SearchPattern.REGEX,
        language_code: LocaleCode = EN_US,
        limit: int = 30,
        next_page_id: Optional[str] = None,
        auth_key: Optional[str] = None,
    ) -> Tuple[List[ThingObject], str]:
        """
         Search for matches in literals.

         Parameters
         ----------
         search_term: str
             Search term.
         literal: OntologyPropertyReference
             Literal used for the search
         pattern: SearchPattern (default:= SearchPattern.REGEX)
             A search pattern. The chosen search pattern must fit the type of the entity.
         language_code: LocaleCode
             ISO-3166 Country Codes and ISO-639 Language Codes in the format '<language_code>_<country>', e.g., en_US.
         limit: int (default:= 30)
             Size of the page for pagination.
         next_page_id: Optional[str] [default:=None]
             ID of the next page within pagination.
         auth_key: Optional[str] [default:=None]
             Auth key from user if not set, the client auth key will be used
         Returns
         -------
         results: List[ThingObject]
            List of things matching the search term
        next_page_id: str
            ID of the next page.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.SEARCH_LITERALS_ENDPOINT}"
        parameters: Dict[str, Any] = {
            VALUE: search_term,
            LITERAL_PARAMETER: literal.iri,
            LOCALE_TAG: language_code,
            LIMIT: str(limit),
            SEARCH_PATTERN_PARAMETER: pattern.value,
        }
        # Only add the next page id if it is not None
        if next_page_id is not None:
            parameters[NEXT_PAGE_ID_TAG] = next_page_id
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            params=parameters,
            timeout=DEFAULT_TIMEOUT,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error(
                f"Search on literals {search_term} failed. ",
                response,
                parameters=parameters,
            )
        entities_result, n_p = await AsyncWacomKnowledgeService.__search_results__(
            cast(Dict[str, Any], response.content)
        )
        return entities_result, n_p

    async def search_relation(
        self,
        relation: OntologyPropertyReference,
        language_code: LocaleCode,
        subject_uri: Optional[str] = None,
        object_uri: Optional[str] = None,
        limit: int = 30,
        next_page_id: Optional[str] = None,
        auth_key: Optional[str] = None,
    ) -> Tuple[List[ThingObject], str]:
        """
         Search for matches in literals.

         Parameters
         ----------
         relation: OntologyPropertyReference
             Search term.
         language_code: LocaleCode
             ISO-3166 Country Codes and ISO-639 Language Codes in the format '<language_code>_<country>', e.g., en_US.
         subject_uri: Optional[str] [default:=None]
             URI of the subject
         object_uri: Optional[str] [default:=None]
             URI of the object
         limit: int (default:= 30)
             Size of the page for pagination.
         next_page_id: Optional[str] [default:=None]
             ID of the next page within pagination.
         auth_key: Optional[str] [default:=None]
             Auth key from user if not set, the client auth key will be used

         Returns
         -------
         results: List[ThingObject]
            List of things matching the search term
         next_page_id: str
            ID of the next page.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.SEARCH_RELATION_ENDPOINT}"
        parameters: Dict[str, Any] = {
            RELATION_URI: relation.iri,
            LOCALE_TAG: language_code,
            LIMIT: str(limit),
        }
        if subject_uri is not None and object_uri is not None:
            raise WacomServiceException("Only one parameter is allowed: either subject_uri or object_uri!")
        if subject_uri is None and object_uri is None:
            raise WacomServiceException("At least one parameters is must be defined: either subject_uri or object_uri!")
        if subject_uri is not None:
            parameters[SUBJECT_URI] = subject_uri
        if object_uri is not None:
            parameters[OBJECT_URI] = object_uri
        # Only add the next page id if it is not None
        if next_page_id is not None:
            parameters[NEXT_PAGE_ID_TAG] = next_page_id
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            params=parameters,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error(
                f"Search on: subject:={subject_uri}, relation {relation.iri}, " f"object:= {object_uri} failed. ",
                response,
                parameters=parameters,
            )
        entities_result, n_p = await AsyncWacomKnowledgeService.__search_results__(
            cast(Dict[str, Any], response.content)
        )
        return entities_result, n_p

    async def search_description(
        self,
        search_term: str,
        language_code: LocaleCode,
        limit: int = 30,
        auth_key: Optional[str] = None,
        next_page_id: Optional[str] = None,
    ) -> Tuple[List[ThingObject], str]:
        """Search for matches in the description.

        Parameters
        ----------
        search_term: str
            Search term.
        language_code: LocaleCode
            ISO-3166 Country Codes and ISO-639 Language Codes in the format '<language_code>_<country>', e.g., en_US.
        limit: int  (default:= 30)
            Size of the page for pagination.
        auth_key: Optional[str] [default:=None]
            Auth key from user if not set, the client auth key will be used
        next_page_id: Optional[str] [default:=None]
            ID of the next page within pagination.

        Returns
        -------
        results: List[ThingObject]
            List of things matching the search term
        next_page_id: str
            ID of the next page.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.
        """
        url: str = f"{self.service_base_url}{AsyncWacomKnowledgeService.SEARCH_DESCRIPTION_ENDPOINT}"
        parameters: Dict[str, Any] = {
            SEARCH_TERM: search_term,
            LOCALE_TAG: language_code,
            LIMIT: str(limit),
        }
        # Only add the next page id if it is not None
        if next_page_id is not None:
            parameters[NEXT_PAGE_ID_TAG] = next_page_id
        session: AsyncSession = await self.asyncio_session()
        response: ResponseData = await session.get(
            url,
            params=parameters,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise await handle_error(
                f"Search on descriptions {search_term} failed. ",
                response,
                parameters=parameters,
            )
        entities_result, n_p = await AsyncWacomKnowledgeService.__search_results__(
            cast(Dict[str, Any], response.content)
        )
        return entities_result, n_p

    @staticmethod
    async def __search_results__(
        response: Dict[str, Any],
    ) -> Tuple[List[ThingObject], str]:
        results: List[ThingObject] = []
        for elem in response[RESULT_TAG]:
            results.append(ThingObject.from_dict(elem))
        return results, response[NEXT_PAGE_ID_TAG]

    async def link_personal_entities(
        self,
        text: str,
        language_code: LocaleCode = EN_US,
        auth_key: Optional[str] = None,
    ) -> List[KnowledgeGraphEntity]:
        """
        Performs Named Entities Linking on a text. It only finds entities which are accessible by the user identified by
        the auth key.

        Parameters
        ----------
        auth_key: str
            Auth key identifying a user within the Wacom personal knowledge service.
        text: str
            Text where the entities shall be tagged in.
        language_code: LocaleCode
            ISO-3166 Country Codes and ISO-639 Language Codes in the format '<language_code>_<country>', e.g., 'en_US'.

        Returns
        -------
        entities: List[KnowledgeGraphEntity]
            List of knowledge graph entities.

        Raises
        ------
        WacomServiceException
            If the Named Entities Linking service returns an error code.
        """
        named_entities: List[KnowledgeGraphEntity] = []
        url: str = f"{self.service_base_url}{self.NAMED_ENTITY_LINKING_ENDPOINT}"

        payload: Dict[str, str] = {LOCALE_TAG: language_code, TEXT_TAG: text}

        # Create a session and mount the retry adapter
        session: AsyncSession = await self.asyncio_session()

        response: ResponseData = await session.post(
            url,
            json=payload,
            verify_ssl=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            results: List[Dict[str, Any]] = cast(List[Dict[str, Any]], response.content)
            for e in results:
                entity_types: List[str] = []
                # --------------------------- Entities content ---------------------------------------------------
                source: Optional[EntitySource] = None
                if "uri" in e:
                    source = EntitySource(e["uri"], KnowledgeSource.WACOM_KNOWLEDGE)
                # --------------------------- Ontology types ---------------------------------------------------
                if "type" in e:
                    entity_types.append(e["type"])
                # ----------------------------------------------------------------------------------------------
                start: int = e["startPosition"]
                end: int = e["endPosition"]
                entity_source: EntitySource = (
                    source if source is not None else EntitySource("", KnowledgeSource.WACOM_KNOWLEDGE)
                )
                ne: KnowledgeGraphEntity = KnowledgeGraphEntity(
                    ref_text=text[start : end + 1],
                    start_idx=start,
                    end_idx=end,
                    label=e["value"],
                    confidence=0.0,
                    source=entity_source,
                    content_link="",
                    ontology_types=entity_types,
                    entity_type=EntityType.PERSONAL_ENTITY,
                    tokens=e.get("tokens"),
                    token_indexes=e.get("tokenIndexes"),
                )
                ne.relevant_type = OntologyClassReference.parse(e["type"])
                named_entities.append(ne)
        else:
            raise await handle_error(
                f"Named entity linking for text:={text}@{language_code} failed. ",
                response,
                parameters=payload,
            )
        return named_entities
