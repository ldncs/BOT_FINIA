"""Exceções tipadas da camada de domínio e serviços."""


class FiniaError(Exception):
    """Erro base da aplicação."""


class ValidationError(FiniaError):
    """Entrada ou regra de negócio inválida."""


class NotFoundError(FiniaError):
    """Recurso inexistente ou inacessível ao usuário."""


class ForbiddenError(FiniaError):
    """Violação de isolamento ou permissão."""


class AmbiguityError(FiniaError):
    """Múltiplos candidatos encontrados exigindo escolha."""


class AIUnavailableError(FiniaError):
    """API de IA indisponível ou retornou resposta inválida."""
