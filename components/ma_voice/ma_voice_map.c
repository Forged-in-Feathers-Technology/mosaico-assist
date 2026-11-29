#include "ma_voice_map.h"

#include "ma_face_model.h"
#include "ma_voice_core.h"

int ma_voice_map_error(int voice_error)
{
    switch (voice_error) {
    case MA_VOICE_ERR_NONE:
        return MA_FACE_ERR_NONE;
    case MA_VOICE_ERR_NOTHING_HEARD:
        return MA_FACE_ERR_NOTHING_HEARD;
    case MA_VOICE_ERR_HA_UNREACHABLE:
        return MA_FACE_ERR_HA_UNREACHABLE;
    case MA_VOICE_ERR_TOO_LONG:
        return MA_FACE_ERR_TOO_LONG;
    case MA_VOICE_ERR_PIPELINE_ERROR:
        return MA_FACE_ERR_PIPELINE_ERROR;
    case MA_VOICE_ERR_REPLY_AUDIO_FAILED:
        return MA_FACE_ERR_REPLY_AUDIO_FAILED;
    case MA_VOICE_ERR_BUSY:
        return MA_FACE_ERR_BUSY;
    case MA_VOICE_ERR_NO_BRAIN:
        return MA_FACE_ERR_NO_BRAIN;
    case MA_VOICE_ERR_AGENT_NO_KEY:
        return MA_FACE_ERR_AGENT_NO_KEY;
    case MA_VOICE_ERR_AGENT_KEY_REJECTED:
        return MA_FACE_ERR_AGENT_KEY_REJECTED;
    case MA_VOICE_ERR_AGENT_UNREACHABLE:
        return MA_FACE_ERR_AGENT_UNREACHABLE;
    case MA_VOICE_ERR_AGENT_TIMEOUT:
        return MA_FACE_ERR_AGENT_TIMEOUT;
    case MA_VOICE_ERR_HA_AI_FAILED:
        return MA_FACE_ERR_HA_AI_FAILED;
    default:
        return MA_FACE_ERR_PIPELINE_ERROR;  /* never a blank screen for a value this map does not know */
    }
}

int ma_voice_map_answerer(int voice_answerer)
{
    switch (voice_answerer) {
    case MA_VOICE_ANSWER_HA:
        return MA_FACE_ANSWER_HA;
    case MA_VOICE_ANSWER_HA_AI:
        return MA_FACE_ANSWER_HA_AI;
    case MA_VOICE_ANSWER_AGENT:
        return MA_FACE_ANSWER_AGENT;
    case MA_VOICE_ANSWER_NONE:
    default:
        return MA_FACE_ANSWER_NONE;
    }
}

int ma_voice_map_tool_kind(int voice_tool_kind)
{
    switch (voice_tool_kind) {
    case MA_VOICE_TOOL_READ:
        return MA_FACE_TOOL_READ;
    case MA_VOICE_TOOL_CONTROL:
        return MA_FACE_TOOL_CONTROL;
    case MA_VOICE_TOOL_BLOCKED:
        return MA_FACE_TOOL_BLOCKED;
    case MA_VOICE_TOOL_FAILED:
    default:
        return MA_FACE_TOOL_FAILED;
    }
}
