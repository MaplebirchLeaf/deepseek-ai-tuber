# SPDX-License-Identifier: GPL-3.0-only
"""Pure media execution contracts; importing this package starts nothing."""
from .executor import CapabilityExecutor, CapabilityRejected, CommandEnvelope, CommandResult, SpeechRequest
from .audio_adapter import create_audio_executor

__all__ = ['CapabilityExecutor', 'CapabilityRejected', 'CommandEnvelope', 'CommandResult', 'SpeechRequest',
           'create_audio_executor']
