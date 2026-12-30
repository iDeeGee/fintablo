from rest_framework import serializers

from .models import Permission, Role, User


class RoleSerializer(serializers.ModelSerializer):
    permission_codes = serializers.SerializerMethodField()

    class Meta:
        model = Role
        fields = ["id", "code", "name", "description", "is_system", "permission_codes"]

    def get_permission_codes(self, obj):
        return list(obj.role_permissions.values_list("permission__code", flat=True))


class PermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Permission
        fields = ["id", "code", "name", "description", "module"]


class UserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False)
    role_codes = serializers.SerializerMethodField(read_only=True)
    totp_enabled = serializers.SerializerMethodField(read_only=True)
    role_ids = serializers.PrimaryKeyRelatedField(
        source="roles", queryset=Role.objects.all(), many=True, write_only=True, required=False
    )

    class Meta:
        model = User
        fields = [
            "id", "username", "email", "first_name", "last_name",
            "is_active", "is_staff", "password", "role_codes", "role_ids", "totp_enabled", "date_joined", "last_login",
        ]
        read_only_fields = ["id", "date_joined", "last_login"]

    def get_role_codes(self, obj):
        return obj.role_codes

    def get_totp_enabled(self, obj):
        from .totp import totp_enabled

        return totp_enabled(obj)

    def create(self, validated_data):
        roles = validated_data.pop("roles", [])
        password = validated_data.pop("password", "")
        user = User(**validated_data)
        if password:
            user.set_password(password)
        user.save()
        from .models import UserRole

        for role in roles:
            UserRole.objects.create(user=user, role=role)
        return user

    def update(self, instance, validated_data):
        roles = validated_data.pop("roles", None)
        password = validated_data.pop("password", None)
        for key, value in validated_data.items():
            setattr(instance, key, value)
        if password:
            instance.set_password(password)
        instance.save()
        if roles is not None:
            from .models import UserRole

            instance.user_roles.all().delete()
            for role in roles:
                UserRole.objects.create(user=instance, role=role)
        return instance
