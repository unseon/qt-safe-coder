#include <QObject>
#include <vector>

int main()
{
    auto* parent = new QObject;
    auto* child = new QObject(parent);
    std::vector<QObject*> objects{child};
    objects.erase(objects.begin());
    child->parent();
    delete parent;
    return 0;
}
