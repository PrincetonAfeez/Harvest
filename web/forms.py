"""Django form definitions."""

from django import forms


class URLSubmitForm(forms.Form):
    url = forms.URLField(
        label="URL",
        assume_scheme="https",
        widget=forms.URLInput(attrs={"placeholder": "https://example.com"}),
    )
