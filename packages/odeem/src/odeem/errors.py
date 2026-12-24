"""Errores de Odeem. Los mensajes citan modelo y ruta, nunca valores."""


class OdeemError(Exception):
    """Base de todos los errores de la biblioteca."""


class InvalidModelError(OdeemError):
    """La declaración de un modelo es ambigua o contradictoria."""


class InvalidContractError(OdeemError):
    """Un contrato no es compatible con su modelo de origen."""


class InvalidQueryError(OdeemError):
    """Una consulta o escritura no es válida para el modelo."""


class InvalidValueError(InvalidQueryError):
    """El valor no corresponde al tipo del campo."""


class ConflictingUpdateError(InvalidQueryError):
    """Dos operadores escriben la misma ruta o rutas padre/hijo."""


class UnsupportedBsonTypeError(OdeemError):
    """El codec no tiene una representación BSON definida para el valor."""


class NotFoundError(OdeemError):
    """Se exigía un documento y no hubo ninguno."""


class MultipleResultsError(OdeemError):
    """Se exigía a lo sumo un documento y hubo más."""


class ContextError(OdeemError):
    """Base de los errores del ámbito de ejecución."""


class NoActiveContextError(ContextError):
    """No hay ámbito activo ni `using=` explícito."""


class ExpiredContextError(ContextError):
    """El ámbito heredado o el cursor pertenece a un bloque ya cerrado."""


class ContextMismatchError(ContextError):
    """La operación apunta a un ámbito distinto del que le corresponde."""


class ScopeExitError(ContextError):
    """El bloque se cerró desde una tarea o contexto distinto del que lo abrió."""


class TransactionError(ContextError):
    """Uso no permitido de una transacción activa."""


class UnsupportedTransactionError(TransactionError):
    """La topología de MongoDB no admite transacciones."""


class UnknownCommitResultError(TransactionError):
    """El servidor no confirmó si el commit se aplicó."""
