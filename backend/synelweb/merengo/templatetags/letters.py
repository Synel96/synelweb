from django import template
from django.template.base import TokenType

from merengo.translations import translate

register = template.Library()


class TranslatedNode(template.Node):
    def __init__(self, source):
        self.source = source

    def render(self, context):
        source = translate(context["language"], self.source)
        return context.template.engine.from_string(source).nodelist.render(context)


@register.tag
def t(parser, token):
    """{% t %}Szia, {{ order.name }}!{% endt %}: what is inside is the key of the
    translation, which may use the same variables and tags."""
    source = []
    while parser.tokens:
        token = parser.next_token()
        if token.token_type == TokenType.TEXT:
            source.append(token.contents)
        elif token.token_type == TokenType.VAR:
            source.append("{{ %s }}" % token.contents)
        elif token.contents == "endt":
            return TranslatedNode("".join(source))
        else:
            source.append("{%% %s %%}" % token.contents)
    parser.unclosed_block_tag(["endt"])
