import logging

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .chat import reply
from .serializers import ChatRequestSerializer
from .throttles import AssistantBurstThrottle, AssistantDailyThrottle, AssistantGlobalThrottle

logger = logging.getLogger(__name__)


class AssistantChatAPIView(APIView):
    """Syna's answer to a visitor's question.

    The body is the whole conversation so far (at most MAX_MESSAGES, ending
    with the visitor's question); nothing is stored. When Syna can't answer
    (feature off, Gemini failing) it says 200 {"reply": null}, never 500.
    "declined" is true when she turned an off-topic question down.
    A conversation that has grown too long answers 400 {"error": "too_long"}.
    """

    throttle_classes = [AssistantBurstThrottle, AssistantDailyThrottle, AssistantGlobalThrottle]
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        serializer = ChatRequestSerializer(data=request.data)
        if not serializer.is_valid():
            errors = serializer.errors.get("messages")
            if isinstance(errors, list) and "too_long" in errors:
                return Response({"error": "too_long"}, status=status.HTTP_400_BAD_REQUEST)
            return Response({"error": "invalid"}, status=status.HTTP_400_BAD_REQUEST)
        data = serializer.validated_data
        try:
            answer = reply(data["messages"], data["lang"])
        except Exception as error:  # noqa: BLE001 - no answer is fine, a 500 is not
            logger.warning("Syna could not answer: %s", error)
            return Response({"reply": None})
        return Response(answer)
