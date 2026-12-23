import React, { useState } from 'react'
import type ImageInfoDto from "../../../entities/image/types.ts";
import type { AtlasTile } from "../../../entities/image/types.ts";
import { settings } from "../../../shared/config/settings.ts";
import { useImageViewerStore } from '../model/imageViewerStore.ts';
import { AuthenticatedSvgImage } from './AuthenticatedSvgImage';
import getAxiosClient from '../../../shared/api/AxiosClient.ts';
import { apiErrorMessage } from '../../../shared/api/apiError.ts';

const BASE_URL = settings.ConfigData.SERVER_WEB_API_URL;
const apiClient = getAxiosClient(settings.ConfigData.SERVER_API_URL);

interface AtlasPictureProps {
    name?: string | undefined;
    tiles: AtlasTile[];
    onImageClick: (imageInfo: ImageInfoDto, column: number) => void;
    finalWidth: number;
    finalHeight: number;
    backgroundColor: string;
}

export default function AtlasViewer({ name: _name, finalWidth, finalHeight, backgroundColor, tiles, onImageClick }: AtlasPictureProps) {
    // Get the current session from the store
    const { currentSession } = useImageViewerStore();
    const sessionName = currentSession?.name || '';

    const [hoveredArea, setHoveredArea] = useState<string | null>(null);
    const [selectedArea, setSelectedArea] = useState<string | null>(null);


    const handleMouseOver = (areaName: string) => {
        setHoveredArea(areaName);
    };

    const handleMouseOut = () => {
        setHoveredArea(null);
    };

    const handleImageClick = async (tile: AtlasTile) => {
        const areaName = tile.name;
        setSelectedArea((prevSelectedArea) => (prevSelectedArea === areaName ? null : areaName));
        try {
            // Add sessionName parameter to the API call
            const response = await apiClient.get(`/web/images/${areaName}`, {
                params: { sessionName }
            });
            onImageClick(response.data.result, 0);
        } catch (error) {
            console.error('Error fetching image details:', apiErrorMessage(error, 'unknown error'));
        }
    };

    // The atlas is a square picture: fit it.
    const side = Math.min(finalWidth, finalHeight);

    const renderRectangles = () => {
        // Tiles come from the backend as fractions of the atlas picture.
        return tiles.map((tile, index) => {
            const [x1, y1, width, height] = [tile.x * side, tile.y * side, tile.width * side, tile.height * side];

            const circleRadius = 0.0375 * side;   // marker and label, relative to the shown atlas
            const textFontSize = 0.05 * side;

            return (
                <g
                    key={`image-group-${index}`}
                    onClick={() => handleImageClick(tile)}
                    style={{
                        cursor: 'pointer',
                    }}
                >
                    <AuthenticatedSvgImage
                        x={x1}
                        y={y1}
                        width={width}
                        height={height}
                        href={`${BASE_URL}/image_thumbnail?name=${encodeURIComponent(tile.name)}&sessionName=${sessionName}`}
                        dataName={tile.name}
                        onMouseOver={() => handleMouseOver(tile.name)}
                        onMouseOut={handleMouseOut}
                        onClick={() => handleImageClick(tile)}
                        style={{
                            outline:
                                (hoveredArea === tile.name || selectedArea === tile.name) ? '3px solid white' : '',
                            opacity: hoveredArea === tile.name ? 0.7 : 1,
                            cursor: 'pointer',
                            borderRadius: '5px',
                        }}
                    />
                    {hoveredArea === tile.name && (
                        <g style={{ pointerEvents: 'none' }}>
                            <circle
                                cx={x1 + width / 2}
                                cy={y1 + height / 2}
                                r={circleRadius}
                                fill="orange"
                            />
                            <text
                                key={`text-${index}`}
                                x={(x1) + (width / 2)}
                                y={y1 + height / 2 + textFontSize / 3}
                                textAnchor="middle"
                                fill="white"
                                fontSize={`${textFontSize}px`}
                            >
                                {tile.grid ?? ''}
                            </text>
                        </g>
                    )}
                </g>
            );
        });
    };

    return (
        <svg width={side} height={side} xmlns="http://www.w3.org/2000/svg">
            <rect width="100%" height="100%" fill={backgroundColor} />
            {renderRectangles()}
        </svg>
    );
}