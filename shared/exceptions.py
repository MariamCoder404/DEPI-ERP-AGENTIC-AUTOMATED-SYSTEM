class SmartERPError(Exception): pass
class ValidationError(SmartERPError): pass
class PermissionDeniedError(SmartERPError): pass
class ResourceNotFoundError(SmartERPError): pass
class IntegrationError(SmartERPError): pass
