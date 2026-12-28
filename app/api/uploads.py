import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Request
from python_multipart.exceptions import MultipartParseError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from app.core.errors import ServiceError

MAX_FORM_OVERHEAD = 64 * 1024


class BodyError(MultiPartException):
    def __init__(self, problem: ServiceError) -> None:
        super().__init__(problem.message)
        self.problem = problem


async def bounded_body(request: Request, limit: int, timeout: float) -> AsyncGenerator[bytes, None]:
    size = 0
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    chunks = request.stream()
    while True:
        try:
            async with asyncio.timeout_at(deadline):
                chunk = await anext(chunks)
        except StopAsyncIteration:
            return
        except ClientDisconnect as error:
            raise BodyError(
                ServiceError("upload_interrupted", "The upload was interrupted.")
            ) from error
        except TimeoutError as error:
            raise BodyError(
                ServiceError("upload_timeout", "The upload took too long.", 408)
            ) from error
        size += len(chunk)
        if size > limit:
            raise BodyError(
                ServiceError("upload_too_large", "The file exceeds the upload limit.", 413)
            )
        yield chunk


def upload_parser(request: Request, limit: int, timeout: float) -> MultiPartParser:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "multipart/form-data":
        raise ServiceError("invalid_upload_type", "Send the file as multipart form data.", 415)
    body_limit = limit + MAX_FORM_OVERHEAD
    length = request.headers.get("content-length")
    if length is not None and length.isdecimal() and int(length) > body_limit:
        raise ServiceError("upload_too_large", "The file exceeds the upload limit.", 413)
    return MultiPartParser(
        request.headers,
        bounded_body(request, body_limit, timeout),
        max_files=1,
        max_fields=1,
        max_part_size=4096,
    )


async def upload_chunks(upload: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await upload.read(64 * 1024):
        yield chunk


@asynccontextmanager
async def read_upload(
    request: Request, limit: int, timeout: float
) -> AsyncIterator[tuple[AsyncIterator[bytes], str | None]]:
    parser = upload_parser(request, limit, timeout)
    try:
        form = await parser.parse()
    except BodyError as error:
        raise error.problem from error
    except (MultiPartException, MultipartParseError) as error:
        raise ServiceError("invalid_upload", "Send one file and an optional glossary.") from error

    try:
        upload = form.get("file")
        prompt = form.get("initial_prompt")
        if not isinstance(upload, UploadFile) or set(form) - {"file", "initial_prompt"}:
            raise ServiceError("invalid_upload", "Send one file and an optional glossary.")
        if prompt is not None and (not isinstance(prompt, str) or len(prompt) > 1024):
            raise ServiceError("invalid_prompt", "The glossary must be at most 1024 characters.")
        yield upload_chunks(upload), prompt
    finally:
        await form.close()
