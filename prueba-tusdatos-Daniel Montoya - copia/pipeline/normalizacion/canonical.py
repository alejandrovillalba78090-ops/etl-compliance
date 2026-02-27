from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class CanonicalSanctionRecord:
    id_registro: str
    fuente: str
    tipo_sujeto: str  # PERSONA_NATURAL | PERSONA_JURIDICA
    nombres: Optional[str] = None
    apellidos: Optional[str] = None
    aliases: List[str] = field(default_factory=list)
    fecha_nacimiento: Optional[str] = None  # ISO
    nacionalidad: List[str] = field(default_factory=list)
    numero_documento: Optional[str] = None
    tipo_sancion: Optional[str] = None
    fecha_sancion: Optional[str] = None
    fecha_vencimiento: Optional[str] = None
    activo: bool = True
    fecha_ingesta: str = ""
    hash_contenido: str = ""