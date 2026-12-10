-- Historial de envíos y cambios de estado de registro_produccion hacia SIESA.
-- Lo escriben cargar-siesa, el ajuste automático de componentes y el panel (acciones manuales).
-- Es solo de consulta: si la tabla no existe, la API sigue funcionando y omite el historial.
IF OBJECT_ID('dbo.registro_siesa_log', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.registro_siesa_log (
        Id          INT IDENTITY(1, 1) NOT NULL CONSTRAINT PK_registro_siesa_log PRIMARY KEY,
        registro_id INT            NOT NULL,                       -- registro_produccion.Id
        fecha       DATETIME2(0)   NOT NULL CONSTRAINT DF_registro_siesa_log_fecha DEFAULT SYSUTCDATETIME(), -- UTC
        origen      NVARCHAR(60)   NOT NULL,                       -- cargar-siesa, ajuste-componente, panel:<usuario>
        estado      INT            NOT NULL,                       -- estado en que quedó el registro (0, 1, 3, 4)
        bodega      NVARCHAR(10)   NULL,                           -- bodega de entrega (solo envíos)
        cantidad    DECIMAL(18, 4) NULL,                           -- cantidad enviada (solo envíos)
        detalle     NVARCHAR(1000) NULL
    );
    CREATE INDEX IX_registro_siesa_log_registro ON dbo.registro_siesa_log (registro_id, fecha);
    CREATE INDEX IX_registro_siesa_log_fecha ON dbo.registro_siesa_log (fecha) INCLUDE (registro_id, estado);
END;
