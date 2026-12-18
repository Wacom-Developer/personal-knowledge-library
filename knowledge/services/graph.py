# -*- coding: utf-8 -*-
# Copyright © 2021-present Wacom. All rights reserved.
import enum
import gzip
import json
import os
import urllib
from http import HTTPStatus
from pathlib import Path
from typing import Any, Optional, List, Dict, Tuple, Literal, Union, cast
from urllib.parse import urlparse

from requests import Response

from knowledge import logger
from knowledge.base.entity import (
    DATA_PROPERTIES_TAG,
    DESCRIPTIONS_TAG,
    Description,
    TYPE_TAG,
    LABELS_TAG,
    RELATIONS_TAG,
    LOCALE_TAG,
    EntityStatus,
    Label,
    URIS_TAG,
    FORCE_TAG,
    URI_TAG,
    INCLUDE_RELATIONS_TAG,
)
from knowledge.base.language import LocaleCode
from knowledge.base.ontology import (
    DataProperty,
    OntologyPropertyReference,
    ThingObject,
    OntologyClassReference,
    ObjectProperty,
    OntologyUpdateStatus,
    EN_US,
)
from knowledge.base.response import JobStatus, ErrorLogResponse, NewEntityUrisResponse
from knowledge.services import (
    RELATION_TAG,
    TARGET,
    ACTIVATION_TAG,
    PREDICATE,
    OBJECT,
    SUBJECT,
    LIMIT_PARAMETER,
    ESTIMATE_COUNT,
    VISIBILITY_TAG,
    NEXT_PAGE_ID_TAG,
    LISTING,
    TOTAL_COUNT,
    SEARCH_TERM,
    TYPES_PARAMETER,
    LIMIT,
    VALUE,
    LITERAL_PARAMETER,
    SEARCH_PATTERN_PARAMETER,
    SUBJECT_URI,
    RELATION_URI,
    OBJECT_URI,
    DEFAULT_TIMEOUT,
    IS_OWNER_PARAM,
    PRUNE_PARAM,
    IS_BULK_PARAM,
    DEFAULT_MAX_RETRIES,
    DEFAULT_BACKOFF_FACTOR,
    ENTITIES_TAG,
    NEL_PARAM,
    IndexType,
    EXACT_MATCH,
)
from knowledge.services.base import (
    WacomServiceAPIClient,
    WacomServiceException,
    format_exception,
    handle_error,
)
from knowledge.services.helper import descriptions_payload, split_updates, entity_payload
from knowledge.services.users import UserRole

# Number of entity URIs sent per request by `entities`. They are query parameters, so a
# long list has to be split to stay inside the URL length limit of the gateway. Shared
# with the async client's AsyncWacomKnowledgeService.MAX_NUMBER_URIS so both agree.
ENTITY_URI_BATCH_SIZE: int = 40

__all__ = [
    "ENTITY_URI_BATCH_SIZE",
    "SearchPattern",
    "Visibility",
    "WacomKnowledgeService",
    "MIME_TYPE",
]

MIME_TYPE: Dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


# ------------------------------- Enum ---------------------------------------------------------------------------------
class SearchPattern(enum.Enum):
    """
    SearchPattern
    -------------
    Different search pattern for literal search.
    """

    REGEX = "regex"
    """Regular expression search pattern."""
    GT = "gt"
    """Greater than search pattern."""
    GTE = "gte"
    """Greater than or equal search pattern."""
    LT = "lt"
    """Less than search pattern."""
    LTE = "lte"
    """Less than or equal search pattern."""
    EQ = "eq"
    """Equal search pattern."""
    RANGE = "range"
    """Range search pattern."""


class Visibility(enum.Enum):
    """
    Visibility
    ----------
    Visibility of an entity.
    The visibility of an entity determines who can see the entity.
    """

    PRIVATE = "Private"
    """Only the owner of the entity can see the entity."""
    PUBLIC = "Public"
    """Everyone in the tenant can see the entity."""
    SHARED = "Shared"
    """Everyone who joined the group can see the entity."""


# -------------------------------------------- Service API Client ------------------------------------------------------
class WacomKnowledgeService(WacomServiceAPIClient):
    """
    WacomKnowledgeService
    ---------------------
    Client for the Semantic Ink Private knowledge system.

    Operations for entities:
        - Creation of entities
        - Update of entities
        - Deletion of entities
        - Listing of entities

    Parameters
    ----------
    application_name: str
        Name of the application using the service
    service_url: str
        URL of the service
    service_endpoint: str
        Base endpoint

    Examples
    --------
    >>> from knowledge.services.graph import WacomKnowledgeService
    >>> from knowledge.base.ontology import OntologyClassReference, ThingObject, Label
    >>>
    >>> # Initialize the client
    >>> client = WacomKnowledgeService(
    ...     service_url="https://private-knowledge.wacom.com",
    ...     application_name="My App"
    ... )
    >>> client.login(tenant_api_key="<tenant_key>", external_user_id="<user_id>")
    >>>
    >>> # Create an entity
    >>> entity = ThingObject(concept_type=OntologyClassReference.parse("wacom:core#Person"))
    >>> entity.add_label("Albert Einstein", EN_US)
    >>> uri = client.create_entity(entity)
    >>>
    >>> # Retrieve and update an entity
    >>> retrieved = client.entity(uri)
    >>> retrieved.add_label("Einstein", EN_US)
    >>> client.update_entity(retrieved)
    """

    USER_ENDPOINT: str = "user"
    ENTITY_ENDPOINT: str = "entity"
    ENTITY_BULK_ENDPOINT: str = "entity/bulk"
    ENTITY_IMAGE_ENDPOINT: str = "entity/image/"
    ACTIVATIONS_ENDPOINT: str = "entity/activations"
    LISTING_ENDPOINT: str = "entity/types"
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
    REBUILD_VECTOR_SEARCH_INDEX: str = "vector-search/rebuild"
    REBUILD_NEL_INDEX: str = "nel/rebuild"

    def __init__(
        self,
        service_url: str,
        application_name: str = "Knowledge Client",
        base_auth_url: Optional[str] = None,
        service_endpoint: str = "graph/v1",
        verify_calls: bool = True,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_factor: float = DEFAULT_BACKOFF_FACTOR,
    ):
        super().__init__(
            service_url,
            application_name,
            base_auth_url,
            service_endpoint,
            verify_calls,
            max_retries=max_retries,
            backoff_factor=backoff_factor,
        )

    def entity(
        self,
        uri: str,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> ThingObject:
        """
        Retrieve entity information from personal knowledge, using the URI as identifier.

        **Remark: ** Object properties (relations) must be requested separately.

        Parameters
        ----------
        uri: str
            URI of entity
        auth_key: Optional[str]
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        thing: ThingObject
            Entity with is type URI, description, an image/icon, and tags (labels).

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code or the entity is not found in the knowledge graph
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{uri}"
        response: Response = self.request_session.get(
            url,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            e: Dict[str, Any] = response.json()
            thing: ThingObject = ThingObject.from_dict(e)
            return thing
        raise handle_error(f"Retrieving of entity content failed. URI:={uri}.", response)

    def entities(
        self,
        uris: List[str],
        locale: Optional[LocaleCode] = None,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
        batch_size: int = ENTITY_URI_BATCH_SIZE,
    ) -> List[ThingObject]:
        """
        Retrieve entity information from personal knowledge, using the URI as identifier.

        **Remark: ** Object properties (relations) must be requested separately.

        Parameters
        ----------
        uris: List[str]
            List of entities URIs.
        locale: Optional[LocaleCode]
            ISO-3166 Country Codes and ISO-639 Language Codes in the format <language_code>_<country>, e.g., en_US.
        auth_key: Optional[str]
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)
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
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/"
        things: List[ThingObject] = []
        # The URIs travel in the query string, so a long list has to be split: a few hundred
        # of them overrun the URL limit of a typical gateway, which answers 414 instead of
        # returning entities.
        for chunk_idx in range(0, len(uris), batch_size):
            chunk: List[str] = uris[chunk_idx : chunk_idx + batch_size]
            params: Dict[str, Any] = {URIS_TAG: chunk}
            if locale is not None:
                params[LOCALE_TAG] = locale

            response: Response = self.request_session.get(
                url,
                params=params,
                timeout=timeout,
                verify=self.verify_calls,
                overwrite_auth_token=auth_key,
            )
            if not response.ok:
                raise handle_error(f"Retrieving of entity content failed. URIs:={chunk}.", response)
            entities: List[Dict[str, Any]] = response.json()
            for e in entities:
                things.append(ThingObject.from_dict(e))
        return things

    def delete_entities(
        self,
        uris: List[str],
        force: bool = False,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        """
        Delete a list of entities.

        Parameters
        ----------
        uris: List[str]
            List of entity URIS. **Remark: ** More than 100 entities are not possible in one request
        force: bool
            Force deletion process
        auth_key: Optional[str] [default:= None]
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        ValueError
            If more than 100 entities are given
        """
        if len(uris) > 100:
            raise ValueError("Please delete less than 100 entities.")
        if len(uris) == 0:
            raise ValueError("Please provide at least one URI.")
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}"
        params: Dict[str, Any] = {URIS_TAG: uris, FORCE_TAG: force}
        response: Response = self.request_session.delete(
            url,
            params=params,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise handle_error("Deletion of entities failed.", response)

    def delete_entity(
        self,
        uri: str,
        force: bool = False,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        """
        Deletes an entity.

        Parameters
        ----------
        uri: str
            URI of entity
        force: bool
            Force deletion process
        auth_key: Optional[str]
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{uri}"
        response: Response = self.request_session.delete(
            url,
            params={FORCE_TAG: force},
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise handle_error(f"Deletion of entity (URI:={uri}) failed.", response)

    def exists(
        self,
        uri: str,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> bool:
        """
        Check if an entity exists in the knowledge graph.

        Parameters
        ----------
        uri: str -
            URI for entity
        auth_key: Optional[str]
            Auth key from user
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        flag: bool
            Flag if the entity does exist
        """
        try:
            obj: ThingObject = self.entity(
                uri,
                auth_key=auth_key,
                timeout=timeout,
            )
            return obj is not None
        except WacomServiceException:
            return False

    @staticmethod
    def _entity_(entity: ThingObject) -> Dict[str, Any]:
        """
        Constructs and returns the payload of a given entity. This method is used to
        process the `ThingObject` and format or extract specific information to create
        a structured entity payload.

        Parameters
        ----------
        entity : ThingObject
            The entity object that contains the necessary attributes and information
            required to construct the payload.

        Returns
        -------
        dict
            The processed entity payload in dictionary format.
        """
        return entity_payload(entity)

    def create_entity_bulk(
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
            Ignore images
        auth_key: Optional[str]
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds).

        Returns
        -------
        things: List[ThingObject]
            List of entities with URI

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_BULK_ENDPOINT}"
        for bulk_idx in range(0, len(entities), batch_size):
            batch: List[ThingObject] = entities[bulk_idx : bulk_idx + batch_size]
            # Serialise per batch rather than up front: a large import would otherwise hold
            # the payload of every entity in memory before the first request goes out.
            payload: List[Dict[str, Any]] = [WacomKnowledgeService._entity_(e) for e in batch]
            response: Response = self.request_session.post(
                url,
                json=payload,
                timeout=timeout,
                verify=self.verify_calls,
                overwrite_auth_token=auth_key,
            )
            if not response.ok:
                raise handle_error("Pushing entity failed.", response)
            response_dict: Dict[str, Any] = response.json()
            for idx, uri in enumerate(response_dict[URIS_TAG]):
                # Assign the URI before anything that can fail: the entity already exists
                # server-side, and dropping its URI would leave the caller unable to
                # reference it and prone to creating a duplicate on retry.
                entity: ThingObject = entities[bulk_idx + idx]
                entity.uri = uri
                entity_image: Optional[str] = entity.image
                if entity_image is not None and entity_image != "" and not ignore_images:
                    try:
                        self.set_entity_image_url(uri, entity_image, auth_key=auth_key)
                    except WacomServiceException as we:
                        if logger:
                            logger.error(f"Failed to upload image for entity {uri}. {format_exception(we)}")
        return entities

    def create_entity(
        self,
        entity: ThingObject,
        ignore_image: bool = False,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> str:
        """
        Creates entity in the graph.

        Parameters
        ----------
        entity: ThingObject
            Entity object that needs to be created
        ignore_image: bool [default:= False]
            Ignore image.
        auth_key: Optional[str]
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int [default:= 5]
            Timeout for the request
        Returns
        -------
        uri: str
            URI of entity

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        ValueError
            If the entity has no URI
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}"
        payload: Dict[str, Any] = WacomKnowledgeService._entity_(entity)
        response: Response = self.request_session.post(
            url,
            json=payload,
            verify=self.verify_calls,
            timeout=timeout,
            overwrite_auth_token=auth_key,
        )

        if response.ok and not ignore_image:
            entity_uri: str = response.json()[URI_TAG]
            # Set image
            try:
                if entity.image is not None and entity.image.startswith("file:"):
                    p = urlparse(entity.image)
                    self.set_entity_image_local(entity_uri, Path(p.path), auth_key=auth_key)
                elif entity.image is not None and entity.image.startswith("/"):
                    self.set_entity_image_local(entity_uri, Path(entity.image), auth_key=auth_key)
                elif entity.image is not None and entity.image != "":
                    self.set_entity_image_url(entity_uri, entity.image, auth_key=auth_key)
            except WacomServiceException:
                pass
        if response.ok:
            result_uri: str = response.json()[URI_TAG]
            return result_uri
        raise handle_error("Pushing entity failed.", response)

    def update_entity(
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
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Raises
        ------
        ValueError
            If the entity has no URI.
        WacomServiceException
            If the graph service returns an error code
        """
        if entity.uri is None:
            raise ValueError("Entity URI cannot be None for update operation")
        uri: str = entity.uri
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{uri}"
        payload: Dict[str, Any] = WacomKnowledgeService._entity_(entity)
        response: Response = self.request_session.patch(
            url,
            json=payload,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise handle_error("Updating entity failed.", response)

    def add_entity_indexes(
        self,
        entity_uri: str,
        targets: List[IndexType],
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> Dict[IndexType, Any]:
        """
        Updates index targets of an entity. The index targets can be set to "NEL", "ElasticSearch", "VectorSearchWord",
        or "VectorSearchDocument".
        If the target is already set for the entity, there will be no changes.

        Parameters
        ----------
        entity_uri: str
            URI of entity
        targets: List[Literal["NEL", "ElasticSearch", "VectorSearchWord", "VectorSearchDocument"]]
            List of indexing targets
        auth_key: Optional[str]
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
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
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{entity_uri}/indexes"

        response: Response = self.request_session.patch(
            url,
            json=targets,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            return cast(Dict[IndexType, Any], response.json())
        raise handle_error("Updating entity indexes failed.", response)

    def remove_entity_indexes(
        self,
        entity_uri: str,
        targets: List[IndexType],
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> Dict[IndexType, Any]:
        """
        Deletes the search index for a given entity.

        Parameters
        ----------
        entity_uri: str
            URI of entity
        targets: List[Literal["NEL", "ElasticSearch", "VectorSearchWord", "VectorSearchDocument"]]
            List of indexing targets
        auth_key: Optional[str]
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        update_status: Dict[str, Any]
            Status per target (depending on the targets of entity and the ones set in the request), e.g.,
            response will only contain {"NEL: "DELETE"}, if NEL is the only target in the request.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{entity_uri}/indexes"
        response: Response = self.request_session.delete(
            url,
            json=targets,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            return cast(Dict[IndexType, Any], response.json())
        raise handle_error("Deleting entity indexes failed.", response)

    def relations(
        self,
        uri: str,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> Dict[OntologyPropertyReference, ObjectProperty]:
        """
        Retrieve the relations (object properties) of an entity.

        Parameters
        ----------
        uri: str
            Entity URI of the source
        auth_key: Optional[str]
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)
        Returns
        -------
        relations: Dict[OntologyPropertyReference, ObjectProperty]
            All relations a dict

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{urllib.parse.quote(uri)}/relations"
        response: Response = self.request_session.get(
            url,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            rel: List[Any] = response.json().get(RELATIONS_TAG)
            return ObjectProperty.create_from_list(rel)
        raise handle_error("Retrieving relations failed.", response)

    def labels(
        self,
        uri: str,
        locale: LocaleCode = EN_US,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> List[Label]:
        """
        Extract list labels of entity.

        Parameters
        ----------
        uri: str
            Entity URI of the source
        locale: LocaleCode  [default:= EN_US]
            ISO-3166 Country Codes and ISO-639 Language Codes in the format <language_code>_<country>, e.g., en_US.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        labels: List[Label]
            List of labels of an entity.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{uri}/labels"
        response: Response = self.request_session.get(
            url,
            params={LOCALE_TAG: locale},
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            response_dict: Dict[str, Any] = response.json()
            if LABELS_TAG in response_dict:
                return [Label.create_from_dict(label) for label in response_dict[LABELS_TAG]]
            return []
        raise handle_error("Retrieving labels failed.", response)

    def descriptions(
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
            f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{urllib.parse.quote(uri)}/descriptions"
        )
        response: Response = self.request_session.get(
            url,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise handle_error("Retrieving the descriptions failed.", response)
        return WacomKnowledgeService._descriptions_(response)

    def update_descriptions(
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

        Examples
        --------
        >>> # replaces the whole set: any other locale the entity had is dropped
        >>> client.update_descriptions(uri, [Description("A digital pen.", EN_US)])
        >>> # to change one locale without losing the others, send them all back
        >>> current = client.descriptions(uri)
        >>> client.update_descriptions(uri, current + [Description("Ein Stift.", DE_DE)])
        >>> client.update_descriptions(uri, [])      # removes every description
        >>> client.update_descriptions(uri, None)    # changes nothing
        """
        url: str = (
            f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{urllib.parse.quote(uri)}/descriptions"
        )
        payload: Dict[str, Any] = {} if descriptions is None else {DESCRIPTIONS_TAG: descriptions_payload(descriptions)}
        response: Response = self.request_session.patch(
            url,
            json=payload,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise handle_error("Updating the descriptions failed.", response)
        return WacomKnowledgeService._descriptions_(response)

    @staticmethod
    def _descriptions_(response: Response) -> List[Description]:
        """
        Parse a `DescriptionsResponseModel` body.

        Parameters
        ----------
        response: Response
            Response of a descriptions request. A 204 carries no body.

        Returns
        -------
        descriptions: List[Description]
            Parsed descriptions, empty when the response carries none.
        """
        if response.status_code == HTTPStatus.NO_CONTENT:
            return []
        response_dict: Dict[str, Any] = response.json()
        return [Description.create_from_dict(desc) for desc in response_dict.get(DESCRIPTIONS_TAG) or []]

    def literals(
        self,
        uri: str,
        locale: LocaleCode = EN_US,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> List[DataProperty]:
        """
        Collect all literals of entity.

        Parameters
        ----------
        uri: str
            Entity URI of the source
        locale: LocaleCode  [default:= EN_US]
            ISO-3166 Country Codes and ISO-639 Language Codes in the format <language_code>_<country>, e.g., en_US.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        labels: List[DataProperty]
            List of entity data properties.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{uri}/literals"
        response: Response = self.request_session.get(
            url,
            params={LOCALE_TAG: locale},
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            literals: List[Any] = response.json().get(DATA_PROPERTIES_TAG)
            return DataProperty.create_from_list(literals)
        raise handle_error(f"Failed to pull literals for {uri}.", response)

    def create_relation(
        self,
        source: str,
        relation: OntologyPropertyReference,
        target: str,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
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
            Entity URI of the source
        relation: OntologyPropertyReference
            ObjectProperty property
        target: str
            Entity URI of the target
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code. A 409 means the relation already
            exists - including when it was created implicitly as the inverse of another.
            A 4xx also follows when the source or the target violates the property's
            declared domain or range.

        Examples
        --------
        >>> client.create_relation(source=parent_uri, relation=LINKED_TO, target=detail_uri)
        >>> relations = client.relations(detail_uri)
        >>> # the inverse is already there, without a second create_relation
        >>> assert parent_uri in relations[LINKED_FROM].outgoing_uris
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{source}/relation"
        params: Dict[str, str] = {RELATION_TAG: relation.iri, TARGET: target}
        response: Response = self.request_session.post(
            url,
            params=params,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise handle_error("Creation of relation failed.", response)

    def create_relations_bulk(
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
            Entity URI of the source
        relations: Dict[OntologyPropertyReference, List[str]]
            ObjectProperty property and targets mapping.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{source}/relations"
        for updates in split_updates(relations):
            response: Response = self.request_session.post(
                url,
                timeout=timeout,
                json=updates,
                verify=self.verify_calls,
                overwrite_auth_token=auth_key,
            )
            if not response.ok:
                raise handle_error("Creation of relation failed.", response)

    def remove_relation(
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
            Entity uri of the source
        relation: OntologyPropertyReference
            ObjectProperty property
        target: str
            Entity uri of the target
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code
        """
        if auth_key is None:
            auth_key, _ = self.handle_token()
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/{source}/relation"
        params: Dict[str, str] = {RELATION_TAG: relation.iri, TARGET: target}
        # Get response
        response: Response = self.request_session.delete(url, params=params, timeout=timeout, verify=self.verify_calls)
        if not response.ok:
            raise handle_error("Removal of relation failed.", response)

    def activations(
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
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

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
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ACTIVATIONS_ENDPOINT}"
        params: Dict[str, Any] = {URIS_TAG: uris, ACTIVATION_TAG: depth}
        response: Response = self.request_session.get(
            url,
            params=params,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            entities: Dict[str, Any] = response.json()
            things: Dict[str, ThingObject] = {e[URI_TAG]: ThingObject.from_dict(e) for e in entities[ENTITIES_TAG]}
            relations: List[Tuple[str, OntologyPropertyReference, str]] = []
            for r in entities[RELATIONS_TAG]:
                relation: OntologyPropertyReference = OntologyPropertyReference.parse(r[PREDICATE])
                relations.append((r[SUBJECT], relation, r[OBJECT]))
                if r[SUBJECT] in things:
                    things[r[SUBJECT]].add_relation(ObjectProperty(relation, outgoing=[r[OBJECT]]))
            return things, relations
        raise handle_error(f"Activation failed. uris:= {uris} activation:={depth}).", response)

    def activation(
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
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds).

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
            f"{self.service_base_url}{WacomKnowledgeService.ENTITY_ENDPOINT}/" f"{urllib.parse.quote(uri)}/activation"
        )
        params: Dict[str, Any] = {ACTIVATION_TAG: depth}
        response: Response = self.request_session.get(
            url,
            params=params,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            entities: Dict[str, Any] = response.json()
            things: Dict[str, ThingObject] = {e[URI_TAG]: ThingObject.from_dict(e) for e in entities[ENTITIES_TAG]}
            relations: List[Tuple[str, OntologyPropertyReference, str]] = []
            for r in entities[RELATIONS_TAG]:
                relation: OntologyPropertyReference = OntologyPropertyReference.parse(r[PREDICATE])
                relations.append((r[SUBJECT], relation, r[OBJECT]))
                if r[SUBJECT] in things:
                    things[r[SUBJECT]].add_relation(ObjectProperty(relation, outgoing=[r[OBJECT]]))
            return things, relations
        raise handle_error(f"Activation failed. uri:={uri} activation:={depth}.", response)

    def listing(
        self,
        filter_type: OntologyClassReference,
        page_id: Optional[str] = None,
        limit: int = 30,
        locale: Optional[LocaleCode] = None,
        visibility: Optional[Visibility] = None,
        is_owner: Optional[bool] = None,
        estimate_count: bool = False,
        include_relations: bool = False,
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
        locale: Optional[LanguageCode] = [default:=None]
            ISO-3166 Country Codes and ISO-639 Language Codes in the format '<language_code>_<country>', e.g., en_US.
        visibility: Optional[Visibility] [default:=None]
            Filter the entities based on its visibilities
        is_owner: Optional[bool] = [default:=None]
            Filter the entities based on its owner
        estimate_count: bool = [default:=False]
            Request an estimate of the entities in a tenant.
        include_relations: bool = [default:=False]
            Include relations in the response.
        auth_key: Optional[str] = [default:=None]
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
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
        url: str = f"{self.service_base_url}{WacomKnowledgeService.LISTING_ENDPOINT}"
        # Parameter with filtering and limit
        parameters: Dict[str, Any] = {
            TYPE_TAG: filter_type.iri,
            LIMIT_PARAMETER: limit,
            ESTIMATE_COUNT: estimate_count,
        }
        if locale:
            parameters[LOCALE_TAG] = locale
        if visibility:
            parameters[VISIBILITY_TAG] = str(visibility.value)
        if is_owner:
            parameters[IS_OWNER_PARAM] = str(is_owner)
        # If filtering is configured
        if page_id:
            parameters[NEXT_PAGE_ID_TAG] = page_id
        if include_relations:
            parameters[INCLUDE_RELATIONS_TAG] = str(include_relations)

        # Send request
        response: Response = self.request_session.get(
            url,
            params=parameters,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        # If the response is successful
        if response.ok:
            entities_resp: Dict[str, Any] = response.json()
            next_page_id: str = entities_resp[NEXT_PAGE_ID_TAG]
            estimated_total_number: int = entities_resp.get(TOTAL_COUNT, 0)
            entities: List[ThingObject] = []
            if LISTING in entities_resp:
                for e in entities_resp[LISTING]:
                    thing: ThingObject = ThingObject.from_dict(e)
                    thing.status_flag = EntityStatus.SYNCED
                    entities.append(thing)
            return entities, estimated_total_number, next_page_id
        raise handle_error(
            f"Failed to list the entities (since:= {page_id}, limit:={limit}).",
            response,
        )

    def search_all(
        self,
        search_term: str,
        language_code: LocaleCode,
        types: List[OntologyClassReference],
        limit: int = 30,
        next_page_id: Optional[str] = None,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> Tuple[List[ThingObject], str]:
        """Search term in labels, literals, and description.

        Parameters
        ----------
        auth_key: str
            Auth key from user
        search_term: str
            Search term.
        language_code: LocaleCode
            ISO-3166 Country Codes and ISO-639 Language Codes in the format '<language_code>_<country>', e.g., en_US.
        types: List[OntologyClassReference]
            Limits the types for search.
        limit: int  (default:= 30)
            Size of the page for pagination.
        next_page_id: Optional[str] (default:=None)
            ID of the next page within pagination.
        timeout: int
            Timeout for the request (default: 60 seconds)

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
        url: str = f"{self.service_base_url}{WacomKnowledgeService.SEARCH_TYPES_ENDPOINT}"
        parameters: Dict[str, Any] = {
            SEARCH_TERM: search_term,
            LOCALE_TAG: language_code,
            TYPES_PARAMETER: [ot.iri for ot in types],
            LIMIT: limit,
            NEXT_PAGE_ID_TAG: next_page_id,
        }
        response: Response = self.request_session.get(
            url,
            params=parameters,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            return WacomKnowledgeService._search_results_(response.json())
        raise handle_error(f"Search on labels {search_term} failed. ", response)

    def search_labels(
        self,
        search_term: str,
        language_code: LocaleCode,
        exact_match: bool = False,
        limit: int = 30,
        next_page_id: Optional[str] = None,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> Tuple[List[ThingObject], str]:
        """Search for matches in labels.

        Parameters
        ----------
        search_term: str
            Search term.
        language_code: LocaleCode
            ISO-3166 Country Codes and ISO-639 Language Codes in the format '<language_code>_<country>', e.g., en_US.
        exact_match: bool  (default:= False)
            If true, only exact matches are returned.
        limit: int  (default:= 30)
            Size of the page for pagination.
        next_page_id: Optional[str] (default:=None)
            ID of the next page within pagination.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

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
        url: str = f"{self.service_base_url}{WacomKnowledgeService.SEARCH_LABELS_ENDPOINT}"
        parameters: Dict[str, Any] = {
            SEARCH_TERM: search_term,
            LOCALE_TAG: language_code,
            EXACT_MATCH: str(exact_match),
            LIMIT: limit,
        }
        if next_page_id:
            parameters[NEXT_PAGE_ID_TAG] = next_page_id
        response: Response = self.request_session.get(
            url,
            params=parameters,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            return WacomKnowledgeService._search_results_(response.json())
        raise handle_error(f"Search on labels {search_term} failed. ", response)

    def search_literal(
        self,
        search_term: str,
        literal: OntologyPropertyReference,
        pattern: SearchPattern = SearchPattern.REGEX,
        language_code: LocaleCode = EN_US,
        limit: int = 30,
        next_page_id: Optional[str] = None,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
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
             The search pattern. The chosen search pattern must fit the type of the entity.
         language_code: LocaleCode (default:= EN_US)
             ISO-3166 Country Codes and ISO-639 Language Codes in the format '<language_code>_<country>', e.g., en_US.
         limit: int (default:= 30)
             Size of the page for pagination.
         next_page_id: Optional[str] (default:=None)
             ID of the next page within pagination.
         auth_key: Optional[str] (default:= None)
             If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
         timeout: int (default:= 60 seconds)
             Timeout for the request (default: 60 seconds)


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
        url: str = f"{self.service_base_url}{WacomKnowledgeService.SEARCH_LITERALS_ENDPOINT}"
        parameters: Dict[str, Any] = {
            VALUE: search_term,
            LITERAL_PARAMETER: literal.iri,
            LOCALE_TAG: language_code,
            LIMIT_PARAMETER: limit,
            SEARCH_PATTERN_PARAMETER: pattern.value,
            NEXT_PAGE_ID_TAG: next_page_id,
        }
        response: Response = self.request_session.get(
            url,
            params=parameters,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            return WacomKnowledgeService._search_results_(response.json())
        raise handle_error(f"Search on literals {search_term} failed. ", response)

    def search_relation(
        self,
        relation: OntologyPropertyReference,
        language_code: LocaleCode,
        subject_uri: Optional[str] = None,
        object_uri: Optional[str] = None,
        limit: int = 30,
        next_page_id: Optional[str] = None,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> Tuple[List[ThingObject], str]:
        """
         Search for matches in literals.

         Parameters
         ----------
         relation: OntologyPropertyReference
             Search term.
         language_code: LocaleCode
             ISO-3166 Country Codes and ISO-639 Language Codes in the format '<language_code>_<country>', e.g., en_US.
         subject_uri: Optional[str] (default:=None)
             URI of the subject
         object_uri: Optional[str] (default:=None)
             URI of the object
         limit: int (default:= 30)
             Size of the page for pagination.
         next_page_id: Optional[str] (default:=None)
             ID of the next page within pagination.
         auth_key: Optional[str] = None
             If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
         timeout: int
             Timeout for the request (default: 60 seconds)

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
        url: str = f"{self.service_base_url}{WacomKnowledgeService.SEARCH_RELATION_ENDPOINT}"
        parameters: Dict[str, Any] = {
            SUBJECT_URI: subject_uri,
            RELATION_URI: relation.iri,
            OBJECT_URI: object_uri,
            LOCALE_TAG: language_code,
            LIMIT: limit,
            NEXT_PAGE_ID_TAG: next_page_id,
        }
        response: Response = self.request_session.get(
            url,
            params=parameters,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            return WacomKnowledgeService._search_results_(response.json())
        raise handle_error(
            f"Search on: subject:={subject_uri}, relation {relation.iri}, " f"object:= {object_uri} failed. ",
            response,
        )

    def search_description(
        self,
        search_term: str,
        language_code: LocaleCode,
        limit: int = 30,
        next_page_id: Optional[str] = None,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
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
        next_page_id: Optional[str] (default:=None)
            ID of the next page within pagination.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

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
        url: str = f"{self.service_base_url}{WacomKnowledgeService.SEARCH_DESCRIPTION_ENDPOINT}"
        parameters: Dict[str, Any] = {
            SEARCH_TERM: search_term,
            LOCALE_TAG: language_code,
            LIMIT: limit,
            NEXT_PAGE_ID_TAG: next_page_id,
        }
        response: Response = self.request_session.get(
            url,
            params=parameters,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            return WacomKnowledgeService._search_results_(response.json())
        raise handle_error(f"Search on labels {search_term}@{language_code} failed. ", response)

    @staticmethod
    def _search_results_(response: Dict[str, Any]) -> Tuple[List[ThingObject], str]:
        """
        Convert response to a list of ThingObjects and next page id.

        Parameters
        ----------
        response: Dict[str, Any]
            Response from the service.

        Returns
        -------
        results: List[ThingObject]
            List of things matching the search term
        next_page_id: str
            ID of the next page.
        """
        results: List[ThingObject] = []
        for elem in response["result"]:
            results.append(ThingObject.from_dict(elem))
        return results, response[NEXT_PAGE_ID_TAG]

    def set_entity_image_local(
        self,
        entity_uri: str,
        path: Path,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> str:
        """Setting the image of the entity.
        The image is stored locally.

        Parameters
        ----------
        entity_uri: str
           URI of the entity.
        path: Path
           The path of image.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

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
            return self.set_entity_image(
                entity_uri,
                image_bytes,
                file_name,
                mime_type,
                auth_key=auth_key,
                timeout=timeout,
            )

    def set_entity_image_url(
        self,
        entity_uri: str,
        image_url: str,
        file_name: Optional[str] = None,
        mime_type: Optional[str] = None,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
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
        file_name: str (default:=None)
            Name of the file. If None, the name is extracted from URL.
        mime_type: str (default:=None)
            Mime type.
        auth_key: Optional[str] (default:=None)
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)
        Returns
        -------
        image_id: str
            ID of uploaded image

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.
        """
        response: Response = self.request_session.get(image_url, timeout=timeout, verify=self.verify_calls)
        if response.ok:
            image_bytes: bytes = response.content
            actual_file_name: str = image_url if file_name is None else file_name
            if mime_type is None:
                _, file_extension = os.path.splitext(actual_file_name.lower())
                if file_extension not in MIME_TYPE:
                    raise handle_error(
                        "Creation of entity image failed. Mime-type cannot be identified or is not supported.",
                        response,
                    )
                mime_type = MIME_TYPE[file_extension]

            return self.set_entity_image(
                entity_uri,
                image_bytes,
                actual_file_name,
                mime_type,
                auth_key=auth_key,
                timeout=timeout,
            )
        raise handle_error("Creation of entity image failed.", response)

    def set_entity_image(
        self,
        entity_uri: str,
        image_byte: bytes,
        file_name: str = "icon.jpg",
        mime_type: str = "image/jpeg",
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> str:
        """Setting the image of the entity.
        The image for the URL is downloaded and then pushed to the backend.

        Parameters
        ----------
        entity_uri: str
           URI of the entity.
        image_byte: bytes
           Binary-encoded image.
        file_name: str (default:=None)
           Name of the file. If None, the name is extracted from URL.
        mime_type: str (default:=None)
           Mime type.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        image_id: str
           ID of uploaded image

        Raises
        ------
        WacomServiceException
           If the graph service returns an error code.
        """
        files: List[Tuple[str, Tuple[str, bytes, str]]] = [("file", (file_name, image_byte, mime_type))]
        url: str = f"{self.service_base_url}{self.ENTITY_IMAGE_ENDPOINT}{urllib.parse.quote(entity_uri)}"
        response: Response = self.request_session.patch(
            url,
            files=files,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
            ignore_content_type=True,
        )
        if response.ok:
            return str(response.json()["imageId"])
        raise handle_error("Creation of entity image failed.", response)

    def import_entities(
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
        files: List[Tuple[str, Tuple[str, bytes, str]]] = [
            ("file", ("import.njson.gz", compressed_data, "application/x-gzip"))
        ]
        url: str = f"{self.service_base_url}{self.IMPORT_ENTITIES_ENDPOINT}"
        response: Response = self.request_session.post(
            url,
            files=files,
            params={IS_BULK_PARAM: str(is_bulk).lower()},
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
            ignore_content_type=True,
        )
        if response.ok:
            return str(response.json()["jobId"])
        raise handle_error("Import endpoint returns an error.", response)

    def import_entities_from_file(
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
            If the file does not exist.
        """
        if not file_path.exists():
            raise FileNotFoundError(f"The file {file_path} does not exist.")
        with file_path.open("rb") as file:
            # Compress the NDJSON string to a gzip byte array
            compressed_data: bytes = file.read()
            files: List[Tuple[str, Tuple[str, bytes, str]]] = [
                ("file", ("import.njson.gz", compressed_data, "application/x-gzip"))
            ]
            url: str = f"{self.service_base_url}{self.IMPORT_ENTITIES_ENDPOINT}"
            response: Response = self.request_session.post(
                url,
                files=files,
                params={IS_BULK_PARAM: str(is_bulk).lower()},
                timeout=timeout,
                verify=self.verify_calls,
                overwrite_auth_token=auth_key,
                ignore_content_type=True,
            )
            if response.ok:
                return str(response.json()["jobId"])
            raise handle_error("Import endpoint returns an error.", response)

    def job_status(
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
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        job_status: JobStatus
            Status of the job
        """
        url: str = f"{self.service_base_url}{self.IMPORT_ENTITIES_ENDPOINT}/{job_id}"
        response: Response = self.request_session.get(
            url,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            return JobStatus.from_dict(response.json())
        raise handle_error(f"Retrieving job status for {job_id} failed.", response)

    def import_error_log(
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
        response: Response = self.request_session.get(
            url,
            timeout=timeout,
            params=params,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            return ErrorLogResponse.from_dict(response.json())
        raise handle_error(f"Retrieving job status for {job_id} failed.", response)

    def import_new_uris(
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

        response: Response = self.request_session.get(
            url,
            timeout=timeout,
            params=params,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if response.ok:
            return NewEntityUrisResponse.from_dict(response.json())
        raise handle_error(f"Retrieving job status for {job_id} failed.", response)

    # ------------------------------------ Admin endpoints -------------------------------------------------------------

    def rebuild_vector_search_index(
        self,
        prune: bool = False,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        """
        Rebuild the vector search index.

        **Remark: **
        Works for users with the role 'TenantAdmin'.

        Parameters
        ----------
        prune: bool
            Prune the index before rebuilding.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.REBUILD_VECTOR_SEARCH_INDEX}"
        params: Dict[str, bool] = {PRUNE_PARAM: prune}
        if self.current_session is None or UserRole.ADMIN.value not in self.current_session.roles:
            raise WacomServiceException('Only users with the role "Admin" can rebuild the vector search index.')

        response: Response = self.request_session.post(
            url,
            params=params,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise handle_error("Rebuilding vector search index failed.", response)

    def rebuild_nel_index(
        self,
        nel_index: Literal["Western", "Japanese"],
        prune: bool = False,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        """
        Rebuild the named entity linking index.

        **Remark: **
        Works for users with the role 'TenantAdmin'

        Parameters
        ----------
        nel_index: Literal['western', 'japanese']
            Named entity linking index to rebuild.
        prune: bool
            Prune the index before rebuilding.
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.REBUILD_NEL_INDEX}"
        params: Dict[str, Union[str, bool]] = {PRUNE_PARAM: prune, NEL_PARAM: nel_index}
        if self.current_session is None or UserRole.ADMIN.value not in self.current_session.roles:
            raise WacomServiceException('Only users with the role "Admin" can rebuild the vector search index.')
        response: Response = self.request_session.post(
            url,
            params=params,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise handle_error("Rebuilding vector search index failed.", response)

    def ontology_update(
        self,
        fix: bool = False,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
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
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code and the apply was not accepted. A 400
            means no committed version exists, or a failed / pending update must be fixed
            first. A 409 means the committed version is already applied, the committed
            version is older than the applied one, an import job is running, or the apply
            failed mid-flight and has to be resumed with `fix=True`.
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ONTOLOGY_UPDATE_ENDPOINT}{'/fix' if fix else ''}"
        response: Response = self.request_session.patch(
            url,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise handle_error("Ontology update fails.", response)

    def ontology_update_status(
        self,
        auth_key: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> OntologyUpdateStatus:
        """
        Retrieve the status of the tenant's ontology update.

        **Remark: **
        Works for users with the role 'TenantAdmin'.

        `ontology_update` returns as soon as the apply is accepted, so this is how a caller
        learns that the background work finished (`is_idle`) or failed (`has_failed`).
        Status reads are never blocked by a locked tenant.

        Parameters
        ----------
        auth_key: Optional[str] = None
            If the auth key is set, the logged-in user (if any) will be ignored, and the auth key will be used.
        timeout: int
            Timeout for the request (default: 60 seconds)

        Returns
        -------
        status: OntologyUpdateStatus
            Status of the ontology update. `is_idle` is reported both before the first apply
            and after a completed one.

        Raises
        ------
        WacomServiceException
            If the graph service returns an error code.

        Examples
        --------
        >>> client.ontology_update()
        >>> while not client.ontology_update_status().is_idle:
        ...     time.sleep(2.0)
        """
        url: str = f"{self.service_base_url}{WacomKnowledgeService.ONTOLOGY_UPDATE_ENDPOINT}/status"
        response: Response = self.request_session.get(
            url,
            timeout=timeout,
            verify=self.verify_calls,
            overwrite_auth_token=auth_key,
        )
        if not response.ok:
            raise handle_error("Retrieving the ontology update status failed.", response)
        return OntologyUpdateStatus.from_dict(response.json())
