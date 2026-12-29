"""Calidad de la semilla de intereses (revisión final del PR 2).

Un interés salta el perfil, el tope de la fuente y los mínimos de precio: un término ambiguo
(«portátil» también es «portable», «impermeable» es un adjetivo) manda tarjetas inútiles.
"""

from __future__ import annotations

import json

from discountz.config import load_interests, load_topics
from discountz.domain.community import assign_channel_topic
from discountz.domain.interests import match_interest
from tests.profiles import SPEC_MODES
from tests.unit.test_topic_precision import LABELED, _post

# Títulos reales de los canales y de las fixtures de tiendas que no son lo que busca el interés.
NOT_INTERESTS = (
    "LOFTILLA Mini Massage Gun: Calor, 6 Velocidades, 4 Cabezas - Portátil y Silenciosa",
    'Espejo de maquillaje portátil YEKKOPT 8", LED ajustable, batería recargable 1200mAh',
    "Botiquín de Primeros Auxilios 276 Piezas Portátil",
    "Secador de ropa portátil, secador de viaje de voltaje global, 600W",
    "Cuna portátil para bebé",
    "Bandeja Giratoria Portátil para Snacks y Frutas con Tapa",
    "Barras para flexiones portátiles EYESUN antideslizantes ergonómicas",
    "Base refrigerante para laptop con 5 ventiladores",
    "Procesador de Alimentos Oster 3 Tazas",
    "Procesador de alimentos para bebés.",
    "Manta de Playa Impermeable Secado Rápido Extra Grande",
    "Funda impermeable para colchón",
    "Yineel HC600: Kit de Afeitado y Recorte Todo en Uno, Impermeable y Con Batería",
    "Auranso Shorts Niña Algodón Bicicleta 4 Pack",
    "Bicicleta Estática Spinning con Pantalla",
    "Anti Static Wrist Strap ESD",
    "Computador de Escritorio All in One Lenovo",
    "Organizador de escritorio de bambú",
    "Mochila pañalera para bebé",
    "Diadema para el cabello con perlas",
    "Placa madre ASUS Prime B650 DDR5",
    "Placa base GIGABYTE Z890 AORUS PRO ICE, DDR5, PCIe 5.0, cinco M.2",
    "Mini PC BOSGAME E2 Plus, AMD Ryzen 5 3501U, 8GB DDR4, 256GB SSD, triple pantalla 4K",
    "Enfriador CPU Thermaltake UX400 ARGB 4 tubos cobre 120mm PWM Intel AMD negro",
    "Disipador CPU Thermalright Peerless Assassin 120 SE, 6 tubos de calor",
    "Pulsera inteligente fitness, monitor de frecuencia cardíaca, sueño y estrés 24/7",
    "Pantalla de Monitor Selfie Magnética para Creadores: Control Remoto",
    "Cargador Rápido 20W USB-C 3 Pack iPhone iPad",
    "Funda magnética para iPhone 17 Pro Max",
    "Estabilizador de gimbal 3 ejes DJI OM 5 para smartphone, varilla extensible integrada",
    "Estación de Carga 3 en 1 Anlmz: Carga Rápida para iPhone, Apple Watch y AirPods",
    "Ríe y Aprende Audífonos Juega Conmigo - Fisher Price",
    "Dell ALIENWARE M16 R2 Intel Core Ultra 7 155H CPU 155H RTX 4070 Motherboard",
    # Salieron como tarjeta de un interés en diciembre de 2026 (ADR 0023).
    "Extensor de Monitor Triple IPS 14 Pulgadas FHD 1080p 60Hz Laptomo",
    "Pioneer DJ: DM-40D Powered Monitor Speakers - Black (Pair)-TEX",
    "Eyoyo 7 inch DSR Camera Field Monitor 1280x800 DSLRs Screen Mirroring for iPhone",
    "Bicicleta Spinning Fija Estacionaria Fitness Monitor Pulso Color Negro",
    "Cable USB C a C 6ft Carga Rápida iPhone MacBook",
    "This display-equipped SSD enclosure with power-loss protection is down to just $33",
    "8 Target HDD Hard Drive SSD Data Clone Duplicator Standalone HDDSHARK-8T-BK",
    "Xbox Series X | Disc Gaming Console | 1TB SSD",
    "Apple Mac mini Desktop M6 12-Core, 16GB RAM, 256GB SSD Open box",
    "MSI Mini computadora de escritorio PRO DP21 de 12 M, Intel Core i9-12900, 64 GB RAM, SSD NVMe",
    'Computador Gaming AMD Ryzen 5 5600GT 16GB RAM DDR4 500GB SSD Monitor Asus Tuf 23.8" 146Hz',
    "NEW TYAN GA88-B5631 Thunder HX AI 1U 4-GPU Server Xeon Gold 6150 18C 32GB DDR4",
    "Phanteks Premium Gen5 Vertical GPU Bracket, PCIex16 Gen5, D-RGB Lighting, 220mm",
    "Thermalright HR-SCV-2 Black Graphics Card Mount",
    "NEW AMD EPYC 7453 28-Core 2.75GHz SP3 225W CPU 100-000000319 UNLOCKED TRAY",
    "NEW AMD Ryzen Threadripper PRO 3975WX 32-Core 64-Thread sWRX8 CPU 100-000000086",
    "Botella Minnie Mouse x340 ml",
    "Play-Doh Disney Mickey Mouse Set Apilable Preescolar",
    "Mouse: P.I. For Hire (Nintendo Switch 2) $35 + Free S&H",
    "Word of Mouse",
    "2 PACK Long Range Walkie Talkie 160 Mile Two Way Radio Charge Headset Waterproof",
    "Diadema de Encaje KIDOCHEESE con Flores para Bebés",
    "For SE846 Earbuds Replacement Vocal Music Hybrid HiFi Bass Phone Player NO Cable",
    "Olivia Rodrigo Pink Stereo Cassette Player & Headphones Set 2026 NEW SEALED",
    "Pimax Crystal Super Ultra Wide QLED Virtual Reality Headset with Controllers",
    "RIG Plantronics 4VR - Auriculares VR Gaming exclusivos para PlayStation VR",
    "Pato de Peluche Interactivo Parlante que Repite y Canta 8 Canciones",
    "Belkin’s 25W Pixel/Galaxy 3-in-1 UltraCharge Dock hits $43 Amazon all-time low, more",
    "Microfono Hollyland Lark M2 Combo Duo Celular Cámara iPhone Android",
    "El teléfono celular y su salud",
    "24 tabletas limpiadoras para lavadora con enzimas - ¡CUPÓN!",
    "Limpiador de Lavadora True Fresh / Elimina pelos y residuos, 24 tabletas para un año",
    "48-Ct Gihen Washing Machine Cleaner Tablets w/ Descaler & Odor Remover $9 + Free S&H",
    "Set de 18 Tabletas Aromáticas para Ducha con Aceites Esenciales",
    "Anti-Theft iPad Kiosk Stand for Desk / Secure Metal Tablet Holder for Busines",
    "New iPad Pencil for iPad/iPad Air/iPad Mini/iPad Pro / Silent Shortcuts",
    "Soporte de Teléfono y Tablet Expandible para Auto KLIP XTREME Negro",
    "Creality Raptor Pro Max 3D Scanner - High-Resolution, Rapid Scanning",
    "Give your Apple Watch a titanium band for $59 shipped",
    "Textured black magnetic Apple Watch band hits $14.50 (Save 37%)",
    "Smartwatch Cubitt Jr. x Paw Patrol Chase Blue Boss - Cubitt",
    "BLUWEI Mochila Escolar Niños Capacidad Grande Luminosa",
    "Morral Totto Kids Stitch On The Beach M Azul",
    "Peluche Morral STITCH Ángel 30 cm",
    "Mochila de Pañales Tonyeee, Gran Capacidad Expandible, Incluye Cambiador",
    "Mochila escolar Disney Princess 16 pulgadas, con compartimentos organizadores",
    "Almohadilla de escritorio con calefacción y carga inalámbrica integrada, 15 W",
    "Mini Saco de Boxeo de Escritorio Antiestrés con Ventosa",
    "Ellipse Leg Exerciser as Seen on TV, Under Desk Elliptical Machine,Gift for Xmas",
    "Estación de carga GaN de 165 W, cargador rápido de escritorio USB C de 6 puertos, naranja",
    "Micrófono KALLEY Gamer Alámbrico de Escritorio K-MGE Negro",
    "Jarrón Libro Flores Decoración Jefe Escritorio Acrílico",
    "Organizador 3 Niveles Acrílico Mug Holder Escritorio",
    "Magnetic desk for drawer for Secretlabs Magnus Pro desk - Large",
    "Bicicleta Disney Stitch 12''",
    "Bicicleta Racer Aro 12'' Amarilla & Negro Neon",
    "Bicicleta Racer Aro16'' Llanta Rayo Celeste",
    "Bicicleta Spinning EVOLUTION City",
    "Cable de bloqueo de bicicleta de 5 dígitos, cerradura de bicicleta de combinación",
    "Casco Gw Rc Bicicletas De Ruta Mtb Color Blanco Talla M",
    "MW5 SH-MW501 BLACK SHIMANO SPD Size 10 US 44 EUR Mountain Bike Shoes F.SHIPPING",
    "7000W Peak Electric Dirt Bike 60V 30Ah 50MPH 60Mile Adult Off-Road E Motorcycle",
    "Bicicleta Eléctrica EMOVE Mil para Niños",
    'AZDOME 12" Rear View Mirror Dash Cam WiFi 6 GPS 4K+1080P Front and Rear Car DVR',
    "Mini proyector inalámbrico WiFi 6 y Bluetooth 4K 1080P giratorio 180°",
    "Reolink Home Hub Pro WiFi 6 Security Camera Hub Wireless Local Storage Center",
    "New Cisco Meraki MR44-HW 2.5GHz Wireless Access Point - For Parts",
    "Chaquetas impermeables SUNDAY ROSE niños niñas",
    "Kit de Herramientas de Escultura en Arcilla de 33 Piezas / Multi-funcional para Modelar",
    "Banco Multifuncional Reclinable + Ligas + Predicador",
    "Mueble Multifuncional Niza - Blanco",
    "2-Pk Saker 1\" x 11.5' Retractable Ratchet Straps $22 + Free S&H",
    "Minecraft oficial: cuaderno de actividades, matemáticas 5-6 años",
    "Set de construcción pez linterna mutante Glikid 1235 piezas con luz LED verde",
    "Lámpara de escritorio bola de cristal LED con diseño galaxia 3D, base de madera",
    "Acrylic Jigsaw Puzzle Suncatcher Santa Claus 8 Inch Lantern Window Decor",
    "12V 80W Video Camera Audio Pro DC Power Supply Adapter with 4 pin XLR plug",
    "Vintage Sealed Casio Scientific Calculator FX-991D Solar Plus W/Wallet Case 90s",
)

# Títulos que sí son lo que busca el interés, con el interés que deben sacar.
INTERESTS = {
    "Portátil HP 15-fd0010la Intel Core i5 8GB 512GB SSD": "Portátil",
    "Portátil Lenovo IdeaPad Slim 3 AMD Ryzen 5 16GB": "Portátil",
    "Laptop ASUS Vivobook 15 OLED": "Portátil",
    "Batería portátil 30.000 mAh carga rápida": "Power bank",
    "Parlante Portátil JBL Flip 6": "Parlante",
    "Procesador AMD Ryzen 7 7800X3D": "Procesador",
    "Escritorio de pie ajustable Sweetcrispy 1.2m x 0.6m": "Escritorio",
    "Amseatec Criss Cross Office Chair for $115 + free shipping": "Silla de oficina",
    "Chaqueta impermeable Columbia para hombre": "Chaqueta impermeable",
    "Memoria RAM Kingston Fury 16GB DDR5": "Memoria RAM",
    "Sony WH-1000XM5 Wireless Noise Canceling Headphone": "Audífonos",
    "Física Universitaria Sears Zemansky Volumen 1": "Libros de ingeniería",
    "Rocketbook Spiral Notebook, Executive Size": "Cuadernos",  # no «Portátil»
    "Smartwatch KEEPONFIT para mujer, IP68, monitor de frecuencia cardíaca": "Smartwatch",
    "Memoria RAM para portátil HP 16GB DDR4 SODIMM": "Memoria RAM",
    "Celular REDMI Note 17 Pro 256 5G Negro + Power Bank 165W": "Celular",
    "Parlante Bluedee SK800 10W RGB jack auriculares USB": "Parlante",  # no «Audífonos»
    "Juego de destornilladores de precisión para reparación de celulares": (
        "Destornilladores de precisión"
    ),
    # Con el interés equivocado, o cerca de lo que ahora se excluye.
    "Parlantes Gamer 2.1 RGB Computador Portátil Xtrike Me": "Parlante",
    "Impresora Fotográfica Portátil HP Sprocket 2x3 Con Tecnología Zink Bluetooth": "Impresora",
    "Impresora Multifuncional HP Smart Tank 583 WiFi Hg - Blanco": "Impresora",
    "Morral Totto P Tablet Y Pc Deleg Azul": "Morral",
    "Baseus’ all-in-one 45W power bank charges your iPhone, Apple Watch, and more": "Power bank",
    "Celular HONOR 600e - 512GB - 5G - Gris - RAM 8GB - Cámara 108Mpx + Audifonos": "Celular",
    "Monitor Gaming Lenovo Legion 25-10 HDMI FHD 24.5 Pulgadas": "Monitor",
    'iPad Air 13" Pulgadas 256GB Chip M4 WiFi Azul': "Tablet",
    "46mm Apple Watch Series 12 GPS Smartwatch (Various) $349 + Free S&H": "Smartwatch",
    "Banda XIAOMI Smart Band 9 Active Negro": "Smartwatch",
    "Audífonos de diadema alámbricos Turtle Beach Recon 50P, negro y azul": "Audífonos",
    "Audifonos REDMI Inalambricos Bluetooth In Ear Buds 6 Pro Cancelación de Ruido": "Audífonos",
    "Audífonos Bluetooth Soundcore P30i 45 Horas 2 en 1 Soporte De Celular": "Audífonos",
    "4-Pk 1kg SUNLU PETG 1.75mm 3D Printer Filament (Grey/Magenta) $34": "Impresora 3D",
    "1-Kg 3DHoJor PLA 3D Printing Filament (Transparent Rainbow/ Blue / White) $10": "Impresora 3D",
    "1kg SUNLU PETG Filament (Black) + 800g SUNLU Engineering PP Filament $13.30": "Impresora 3D",
    "DOVOH 4D Self Leveling Green Beam Laser w/ Dual Batteries (No Tripod) $71.25": "Medición",
    "Silla escritorio ejecutiva ajustable mesh negro": "Silla de oficina",
    "Silla Oficina Gerencial Ejecutiva Escritorio Giratoria Negra Vinipiel": "Silla de oficina",
    "Escritorio Altura Ajustable 74-120 Cm Electrico Elevable Color Negro": "Escritorio",
    "Huge 63- by 55-inch dual-motor standing desk drops to $160 (Save $100)": "Escritorio",
    "Tp-link, Router Gigabit Wifi 6 Dual Band Ax3000, Archer Ax53": "Router wifi",
    "Extensor de red wifi 6 TP-Link AX1500 Mbps": "Router wifi",
    "TP-Link RE815X AX5400 Extensor de Rango WiFi 6 Tri-Banda": "Router wifi",
    "Prime Cardholders: 3-Pk Deco 7 Pro WiFi 7 BE10000 Whole Home Mesh System": "Router wifi",
    "Bicicleta MTB 29 Monkey Al Gw Verde-Negro Talla 13": "Bicicleta",
    "40-Pc HOTO Household Tool Kit w/ LED Electric Screwdriver $33.10": "Kit de herramientas",
    "3-Pc SUZUME 72 Teeth Dual-Direction Torque Wrench Set $52.30": "Llaves y copas",
}


def test_seed_skips_known_false_positives() -> None:
    seeds = load_interests().seeds
    wrong = [(t, hit.name) for t in NOT_INTERESTS if (hit := match_interest(t, seeds))]
    assert wrong == []


def test_seed_matches_what_it_is_for() -> None:
    seeds = load_interests().seeds
    got = {t: hit.name if (hit := match_interest(t, seeds)) else None for t in INTERESTS}
    assert got == INTERESTS


def test_seed_rescues_nothing_from_off_topics() -> None:
    """De las 946 ofertas etiquetadas, ninguna de un tema apagado sale por un interés."""
    seeds, rules = load_interests().seeds, load_topics().channel_rules
    rows = [json.loads(line) for line in LABELED.read_text(encoding="utf-8").splitlines()]
    rescued = [
        (row["titulo"], hit.name)
        for row in rows
        if SPEC_MODES.get(assign_channel_topic(_post(row), rules)) == "off"
        and (hit := match_interest(str(row["titulo"]), seeds))
    ]
    assert rescued == []
