from rest_framework import serializers

from .chat import MAX_MESSAGES, MAX_QUESTION_CHARS, MAX_REPLY_CHARS


class MessageSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=["user", "assistant"])
    text = serializers.CharField(max_length=MAX_REPLY_CHARS, trim_whitespace=True)


class ChatRequestSerializer(serializers.Serializer):
    lang = serializers.ChoiceField(choices=["hu", "en", "de"], default="hu")
    messages = MessageSerializer(many=True, allow_empty=False)

    def validate_messages(self, messages):
        if len(messages) > MAX_MESSAGES:
            raise serializers.ValidationError("too_long")
        if messages[-1]["role"] != "user":
            raise serializers.ValidationError("last_not_user")
        if any(m["role"] == "user" and len(m["text"]) > MAX_QUESTION_CHARS for m in messages):
            raise serializers.ValidationError("question_too_long")
        return messages
