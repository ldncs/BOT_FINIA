"""Gerenciamento de estado conversacional persistido em SQLite."""

from finia.state.conversation import ConversationState, clear_state, get_state, set_state

__all__ = ["ConversationState", "clear_state", "get_state", "set_state"]
