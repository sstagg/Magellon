import json
import re
import os
from PIL import Image
from core.exceptions import EntityNotFoundError, FileProcessingError

from config import app_settings


def create_atlas_images(session_name, label_objects):
    canvas_width = 1600
    canvas_height = 1600
    background_color = "black"
    output_format = "PNG"
    images = []
    current_directory = f"{app_settings.directory_settings.MAGELLON_HOME_DIR}/{session_name.lower()}"

    for label, image_info in label_objects.items():

        names = image_info[0]["filename"].split("_")
        save_path = "_".join(names[:-1] + ["atlas.png"])
        file_path = os.path.join(current_directory, "atlases", save_path)
        result = create_atlas_picture(session_name, image_info, canvas_width, canvas_height,
                                            background_color, file_path, output_format)

        html_code,path=result

        if isinstance(result, str):
            return {"error": result}
        else:
            file_path = os.path.join("atlases", save_path)
            images.append({"imageFilePath":file_path,"imageMap": html_code,"canvas_height":canvas_height,"canvas_width":canvas_width})

    return images


def create_atlas_picture(session_name, image_info, final_width, final_height, background_color,
                               save_path, output_format="PNG"):
    try:
        min_x = float('inf')
        areamap=[]
        max_x = float('-inf')
        min_y = float('inf')
        max_y = float('-inf')

        html_code = '{ "name":"atlasmap" , "areas":['
        # Iterate through the array and update the minimum and maximum values
        for obj in image_info:
            min_x = min(min_x, obj['delta_row'])
            max_x = max(max_x, obj['delta_row'])
            min_y = min(min_y, obj['delta_column'])
            max_y = max(max_y, obj['delta_column'])
        # delta_column runs across the picture, delta_row down it.
        canvas_width = int(max_y - min_y + image_info[0]["dimx"])
        canvas_height = int(max_x - min_x + image_info[0]["dimy"])
        # Same scale both ways, centred, so tiles keep their shape.
        scale = min(final_width / canvas_width, final_height / canvas_height)
        offset_x = int((final_width - canvas_width * scale) / 2)
        offset_y = int((final_height - canvas_height * scale) / 2)
        big_picture = Image.new('RGB', (canvas_width, canvas_height), background_color)

        current_directory = f"{app_settings.directory_settings.MAGELLON_HOME_DIR}/{session_name.lower()}"
        separator =""
        for obj in image_info:
            delta_row, delta_column, filename = obj["delta_row"], obj["delta_column"], obj["filename"]
            try:
                file_path = os.path.join(current_directory, "images", filename + ".png")
                small_image = Image.open(file_path)
            except FileNotFoundError:
                raise EntityNotFoundError("Image file", file_path)
            except Exception as e:
                raise FileProcessingError(f"Error loading image {file_path}: {e}")
            x = int(delta_column - min_y )
            y = int(delta_row - min_x )
            big_picture.paste(small_image, (x, y))


            x_coord = int((delta_column - min_y) * scale) + offset_x
            y_coord = int((delta_row - min_x) * scale) + offset_y
            dimx_coord = int(obj['dimx'] * scale)
            dimy_coord = int(obj['dimy'] * scale)

            coords = f"{x_coord} {y_coord} {dimx_coord} {dimy_coord}"

            json_area = {
                "shape": "rect",
                "coords": coords,
                "alt": obj["filename"],
                "data-name": obj["filename"],
                "data-id": obj["id"]
            }

            html_code += separator +"\n"
            html_code += json.dumps(json_area, separators=(",", ":"))
            separator =","
            # html_code += "{"
            # html_code += (
            #     f'"shape": "rect" "coords"="{coords}" "alt"="{obj["filename"]}" "data-name"="{obj["filename"]}" "data-id"="{obj["id"]}" '
            # )
            # html_code += "}"


        big_picture = big_picture.resize((int(canvas_width * scale), int(canvas_height * scale)), Image.LANCZOS)
        final_picture = Image.new('RGB', (final_width, final_height), background_color)
        final_picture.paste(big_picture, (offset_x, offset_y))
        final_picture.save(save_path)
        html_code += ']}'
        return html_code,save_path
    except Exception as e:
        raise FileProcessingError(f"Error creating atlas picture: {str(e)}")


ATLAS_SIZE = 1600   # atlas pictures are this many pixels square (create_atlas_images)
_GRID_NUMBER = re.compile(r"(\d+)gr")


def atlas_tiles(meta: str) -> list:
    """An atlas's image map (the meta saved with it) as tiles ready to draw:
    position and size as fractions of the picture, the image, and its grid number."""
    try:
        areas = json.loads(meta or "{}").get("areas") or []
    except (ValueError, AttributeError):
        return []
    tiles = []
    for area in areas:
        try:
            x, y, w, h = (float(v) / ATLAS_SIZE for v in str(area.get("coords", "")).split())
        except ValueError:
            continue
        name = area.get("data-name") or area.get("alt") or ""
        grid = _GRID_NUMBER.search(name)
        tiles.append({"x": x, "y": y, "width": w, "height": h, "name": name,
                      "id": str(area.get("data-id")) if area.get("data-id") is not None else None,
                      "grid": int(grid.group(1)) if grid else None})
    return tiles
