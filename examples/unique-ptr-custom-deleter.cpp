#include <memory>

int main()
{
    std::unique_ptr<int, void (*)(int*)> owner(
        new int(42), [](int* value) { delete value; });
    int* borrowed = owner.get();
    int value = *borrowed;
    owner.reset();
    return value;
}
