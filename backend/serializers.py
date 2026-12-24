from rest_framework import serializers
class ProjectSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    description = serializers.CharField(default='', allow_blank=True)
    topics = serializers.CharField(default='', allow_blank=True)
    context = serializers.CharField(default='', allow_blank=True)
    prompt = serializers.CharField(default='', allow_blank=True)
    sources = serializers.CharField(default='', allow_blank=True)
    web_search = serializers.BooleanField(default=True)
    brand = serializers.CharField(default='', allow_blank=True)
    color = serializers.RegexField(r'^#[0-9a-fA-F]{6}$', default='#1764d8')
    # Brand palette; the first color is the primary one and is mirrored into `color` for compatibility.
    colors = serializers.ListField(child=serializers.RegexField(r'^#[0-9a-fA-F]{6}$'), required=False, max_length=8)
    audience = serializers.CharField(default='', allow_blank=True)
    fonts = serializers.CharField(default='', allow_blank=True, max_length=300)
    footer = serializers.CharField(default='', allow_blank=True, max_length=80)
    tone = serializers.CharField(default='', allow_blank=True)
    # Only used on create; the account type of an existing project never changes.
    account_type = serializers.ChoiceField(choices=['personal','company'], default='company')
class GenerateSerializer(serializers.Serializer):
    topic = serializers.CharField(default='', allow_blank=True)
    image = serializers.BooleanField(default=False)
    cta = serializers.CharField(default='', allow_blank=True)
    count = serializers.IntegerField(default=1, min_value=1, max_value=5)
    text_prompt = serializers.CharField(default='', allow_blank=True, max_length=4000)
    image_prompt = serializers.CharField(default='', allow_blank=True, max_length=4000)
    language = serializers.ChoiceField(choices=['', 'en', 'de'], default='')
    ratio = serializers.ChoiceField(choices=['1:1', '4:5', '1.91:1', '16:9'], default='1:1')
    theme = serializers.ChoiceField(choices=['auto', 'dark', 'light'], default='auto')
class ImageSerializer(serializers.Serializer):
    image_prompt = serializers.CharField(required=False, allow_blank=True, max_length=4000)
    ratio = serializers.ChoiceField(choices=['1:1', '4:5', '1.91:1', '16:9'], required=False)
    theme = serializers.ChoiceField(choices=['dark', 'light', 'none'], required=False)
class EditSerializer(serializers.Serializer):
    title = serializers.CharField()
    text = serializers.CharField()
class TransitionSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=['Draft','Review','Approved','Scheduled','Published'])
    scheduled_at = serializers.CharField(default=None, allow_null=True, allow_blank=True)
