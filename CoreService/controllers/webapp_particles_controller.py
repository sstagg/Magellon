import json
import uuid
import logging
from datetime import datetime
from typing import List
from uuid import UUID

import mrcfile
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import NoResultFound
from sqlalchemy.orm import Session

from database import get_db
from models.pydantic_models import ParticlePickingDto
from services.picks_summary import picks_summary
from models.sqlalchemy_models import Image, ImageMetaData
from core.sqlalchemy_row_level_security import check_session_access
from dependencies.auth import get_current_user_id

particles_router = APIRouter()

logger = logging.getLogger(__name__)


@particles_router.post("/particle-pickings", summary="creates particle picking metadata for a given image and returns it",
                    status_code=201)
async def create_particle_picking(
    meta_name: str = Query(...),
    image_name_or_oid: str = Query(...),
    db: Session = Depends(get_db),
    user_id: UUID = Depends(get_current_user_id)  # ✅ Authentication required
):
    """
    Create particle picking metadata for an image.

    **Requires:** Authentication
    **Security:** User must have write access to the image's session
    """
    logger.info(f"User {user_id} creating particle picking metadata: {meta_name} for image: {image_name_or_oid}")

    try:
        try:
            # Attempt to convert image_name_or_oid to UUID
            image_uuid = UUID(image_name_or_oid)
            # If convertible to UUID, search by OID
            image = db.query(Image).filter_by(oid=image_uuid).first()
        except ValueError:
            # If not convertible to UUID, search by filename
            image = db.query(Image).filter_by(name=image_name_or_oid).first()

        if not image:
            raise HTTPException(status_code=404, detail="Image not found")

        # ✅ Check session access
        if image.session_id:
            if not check_session_access(user_id, image.session_id, action="write"):
                logger.warning(f"SECURITY: User {user_id} denied particle picking creation for image: {image_name_or_oid}")
                raise HTTPException(status_code=403, detail="Access denied to this image")

    except NoResultFound:
        raise HTTPException(status_code=404, detail="Image not found")

    try:
        # A set with this name on this image already: return it. (The name is
        # unique per image, not across the database.)
        image_meta_data = (db.query(ImageMetaData)
                           .filter(ImageMetaData.image_id == image.oid, ImageMetaData.type == 5,
                                   ImageMetaData.name == meta_name, ImageMetaData.GCRecord.is_(None))
                           .first())
        if image_meta_data is None:
            image_meta_data = ImageMetaData(
                oid=uuid.uuid4(),
                name=meta_name,
                created_date=datetime.now(),
                image_id=image.oid,
                type=5,
            )
            db.add(image_meta_data)
            db.commit()
            db.refresh(image_meta_data)
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    return ParticlePickingDto(
        oid=image_meta_data.oid, name=image_meta_data.name, image_id=image_meta_data.image_id,
        data=image_meta_data.data, data_json=json.dumps(image_meta_data.data_json),
        **picks_summary(image_meta_data.name, image_meta_data.data_json),
    )


@particles_router.get('/particle-pickings')
def get_image_particles(
    img_name: str,
    db: Session = Depends(get_db),
    user_id: UUID = Depends(get_current_user_id)  # ✅ Authentication required
):
    """
    Get particle picking metadata for an image.

    **Requires:** Authentication
    **Security:** User must have access to the image's session
    """
    logger.debug(f"User {user_id} requesting particle pickings for image: {img_name}")

    # ✅ First check if user has access to this image's session
    db_image = db.query(Image).filter(Image.name == img_name).first()
    if not db_image:
        raise HTTPException(status_code=404, detail="Image not found")

    if db_image.session_id:
        if not check_session_access(user_id, db_image.session_id, action="read"):
            logger.warning(f"SECURITY: User {user_id} denied particle pickings access to image: {img_name}")
            raise HTTPException(status_code=403, detail="Access denied to this image")

    result = db.query(ImageMetaData). \
        join(Image, ImageMetaData.image_id == Image.oid). \
        filter(Image.name == img_name). \
        filter(ImageMetaData.type == 5). \
        all()
    if not result:
        return []
    response = []
    for row in result:
        image_meta_data = row
        response.append(ParticlePickingDto(
            oid=image_meta_data.oid,
            name=image_meta_data.name,
            image_id=image_meta_data.image_id,
            # ``data`` carries the algorithm-side metadata (image_shape
            # in particular) the canvas needs to size its viewBox to
            # match pick coordinates. Without it, the frontend has to
            # estimate from the picks' bounding box and drifts ~5%.
            data=image_meta_data.data,
            data_json=json.dumps(image_meta_data.data_json),
            **picks_summary(image_meta_data.name, image_meta_data.data_json),
        ))
    return response




@particles_router.get('/image-shape/{image_oid}', summary="[rows, cols] of the full image")
def get_image_shape(
    image_oid: UUID,
    db: Session = Depends(get_db),
    user_id: UUID = Depends(get_current_user_id)
):
    """The stored image's real size, read from its MRC header: the space
    particle picks are measured in (the picture on screen is a small copy)."""
    image = db.query(Image).filter(Image.oid == image_oid).first()
    if not image:
        raise HTTPException(status_code=404, detail="Image not found")
    if image.session_id and not check_session_access(user_id, image.session_id, action="read"):
        raise HTTPException(status_code=403, detail="Access denied to this image")
    try:
        with mrcfile.open(image.path, header_only=True, permissive=True) as mrc:
            rows, cols = int(mrc.header.ny), int(mrc.header.nx)
        # Circle sizes for drawing picks, in the image's pixels: a default
        # (15 px on a 1024-wide picture) and the most the size slider allows.
        # Å per pixel of this image (camera pixel × binning), for measuring on
        # it; None when the image has no pixel size.
        apix = (round(float(image.pixel_size) * (image.binning_x or 1) * 1e10, 4)
                if image.pixel_size else None)
        return {"image_shape": [rows, cols], "default_radius": max(1, round(cols / 1024 * 15)),
                "max_radius": max(64, round(cols / 8)), "angstrom_per_pixel": apix}
    except (OSError, TypeError, ValueError):
        raise HTTPException(status_code=404, detail="The image file could not be read")


@particles_router.get('/particles/{oid}', summary="gets an image particles json by its unique id")
async def get_image_particle_by_id(
    oid: UUID,
    db: Session = Depends(get_db),
    user_id: UUID = Depends(get_current_user_id)  # ✅ Authentication required
):
    """
    Get particle picking data by metadata OID.

    **Requires:** Authentication
    **Security:** User must have access to the image's session
    """
    logger.debug(f"User {user_id} requesting particle by OID: {oid}")

    ppji = db.query(ImageMetaData).filter(ImageMetaData.Oid == oid).all()
    if not ppji:
        raise HTTPException(status_code=404, detail="No Particlepickingjobitem found for Image")

    # ✅ Check session access via the image
    metadata = ppji[0]
    if metadata.image_id:
        db_image = db.query(Image).filter(Image.oid == metadata.image_id).first()
        if db_image and db_image.session_id:
            if not check_session_access(user_id, db_image.session_id, action="read"):
                logger.warning(f"SECURITY: User {user_id} denied particle access for OID: {oid}")
                raise HTTPException(status_code=403, detail="Access denied to this particle data")

    return metadata.data


@particles_router.put("/particle-pickings", summary="Update particle picking data")
async def update_particle_picking(
    body_req: ParticlePickingDto,
    db_session: Session = Depends(get_db),
    user_id: UUID = Depends(get_current_user_id)  # ✅ Authentication required
):
    """
    Update particle picking data.

    **Requires:** Authentication
    **Security:** User must have write access to the image's session
    """
    logger.info(f"User {user_id} updating particle picking: {body_req.oid}")

    try:
        image_meta_data = db_session.query(ImageMetaData).filter(ImageMetaData.oid == body_req.oid).first()
        if not image_meta_data:
            raise HTTPException(status_code=404, detail="Particle picking  not found")

        # ✅ Check session access via the image
        if image_meta_data.image_id:
            db_image = db_session.query(Image).filter(Image.oid == image_meta_data.image_id).first()
            if db_image and db_image.session_id:
                if not check_session_access(user_id, db_image.session_id, action="write"):
                    logger.warning(f"SECURITY: User {user_id} denied particle picking update for OID: {body_req.oid}")
                    raise HTTPException(status_code=403, detail="Access denied to update this particle data")

        if body_req.data:
            image_meta_data.data_json = json.loads(body_req.data)
        if body_req.image_shape:
            # Without this the picks' scale is unknown when they are reloaded.
            try:
                meta = json.loads(image_meta_data.data) if image_meta_data.data else {}
            except ValueError:
                meta = {}
            meta = meta if isinstance(meta, dict) else {}
            meta["image_shape"] = body_req.image_shape
            image_meta_data.data = json.dumps(meta)

        # db_session.merge(body_req)
        db_session.commit()
        db_session.refresh(image_meta_data)
        logger.info(f"User {user_id} successfully updated particle picking: {body_req.oid}")
    except Exception as e:
        db_session.rollback()
        raise HTTPException(status_code=500, detail=f"Error updating Particle picking : {str(e)}")
    from fastapi.encoders import jsonable_encoder
    return {**jsonable_encoder(image_meta_data), **picks_summary(image_meta_data.name, image_meta_data.data_json)}


@particles_router.delete("/particle-pickings/{oid}", summary="Delete a set of particle picks")
async def delete_particle_picking(
    oid: UUID,
    db_session: Session = Depends(get_db),
    user_id: UUID = Depends(get_current_user_id),
):
    """
    Delete one particle-picking record (a set of picks on one image).

    **Requires:** Authentication
    **Security:** User must have write access to the image's session.
    Only picking records (type 5) can be deleted here.
    """
    record = db_session.query(ImageMetaData).filter(ImageMetaData.oid == oid, ImageMetaData.type == 5).first()
    if not record:
        raise HTTPException(status_code=404, detail="Picks not found")
    if record.image_id:
        db_image = db_session.query(Image).filter(Image.oid == record.image_id).first()
        if db_image and db_image.session_id and not check_session_access(user_id, db_image.session_id, action="write"):
            logger.warning(f"SECURITY: User {user_id} denied deleting particle picking {oid}")
            raise HTTPException(status_code=403, detail="Access denied to delete these picks")
    name = record.name
    try:
        db_session.delete(record)
        db_session.commit()
    except Exception as e:
        db_session.rollback()
        raise HTTPException(status_code=500, detail=f"Error deleting picks: {e}")
    logger.info(f"User {user_id} deleted particle picking {oid} ({name})")
    return {"deleted": str(oid), "name": name}
