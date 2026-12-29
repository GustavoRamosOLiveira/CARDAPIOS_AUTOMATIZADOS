import cloudinary
import cloudinary.uploader

from flask import current_app
from uuid import uuid4


def upload_product_image(file, restaurant_id):
    cloudinary.config(
        cloud_name=current_app.config["CLOUDINARY_CLOUD_NAME"],
        api_key=current_app.config["CLOUDINARY_API_KEY"],
        api_secret=current_app.config["CLOUDINARY_API_SECRET"],
        secure=True,
    )

    result = cloudinary.uploader.upload(
        file,
        folder=f"cardapios/restaurantes/{restaurant_id}/produtos",
        public_id=uuid4().hex,
        resource_type="image",
        allowed_formats=["jpg", "jpeg", "png", "webp"],
        transformation=[
            {
                "width": 1200,
                "height": 1200,
                "crop": "limit",
            },
            {
                "quality": "auto",
                "fetch_format": "auto",
            },
        ],
    )

    return result["secure_url"]